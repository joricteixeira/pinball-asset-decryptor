// padplugin.cpp - "PAD.Controller" for Visual Pinball Standalone (macOS, Linux).
//
// Visual Pinball on Windows creates PAD.Controller through COM (padcontroller.py,
// a pywin32 server). Standalone has no COM: its plugins provide script objects,
// the way its PinMAME plugin provides VPinMAME.Controller (SetCOMObjectOverride).
// This plugin claims "PAD.Controller" the same way and does nothing of its own:
// every member the table's script reaches is one line to padvpxd.py over a Unix
// socket and one line back (the protocol is in padvpxd.py's docstring). All the
// controller's logic stays in Python, shared with Windows.
//
// Built against the plugin headers of the Visual Pinball it runs in
// (build_plugin.sh fetches them); those headers are GPLv3+.

#include "plugins/MsgPlugin.h"
#include "plugins/ScriptablePlugin.h"

#include <cerrno>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <string>
#include <vector>

#include <fcntl.h>
#include <spawn.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <sys/un.h>
#include <unistd.h>

extern char** environ;

namespace PAD {

static const MsgPluginAPI* msgApi = nullptr;
static ScriptablePluginAPI* scriptApi = nullptr;
static unsigned int getScriptApiMsgId = 0;
static uint32_t endpointId = 0;

static void Log(const char* fmt, ...)
{
   va_list ap;
   va_start(ap, fmt);
   fprintf(stderr, "[PAD.Controller] ");
   vfprintf(stderr, fmt, ap);
   fprintf(stderr, "\n");
   va_end(ap);
}

static std::string Home()
{
   const char* h = getenv("HOME");
   return h ? h : "";
}

static std::string SockPath()
{
   const char* p = getenv("PAD_VPX_SOCK");
   return p && *p ? p : Home() + "/.pad-vpx/padvpxd.sock";
}

// ---------------------------------------------------------------- the wire

static std::string Escape(const std::string& s)
{
   std::string o;
   for (char c : s)
      switch (c)
      {
      case '\\': o += "\\\\"; break;
      case '\t': o += "\\t"; break;
      case '\n': o += "\\n"; break;
      case '\r': o += "\\r"; break;
      default: o += c;
      }
   return o;
}

static std::string Unescape(const std::string& s)
{
   std::string o;
   for (size_t i = 0; i < s.size(); i++)
   {
      if (s[i] == '\\' && i + 1 < s.size())
      {
         char c = s[++i];
         o += c == 't' ? '\t' : c == 'n' ? '\n' : c == 'r' ? '\r' : c;
      }
      else
         o += s[i];
   }
   return o;
}

static void SetString(ScriptVariant* r, const std::string& v)
{
   char* p = new char[v.size() + 1];
   memcpy(p, v.c_str(), v.size() + 1);
   r->vString = { [](ScriptString* s) { delete[] s->string; }, p };
}

// rows x cols of int32, as PinMAME's plugin hands ChangedLamps back
static void SetIntArray2(ScriptVariant* r, unsigned rows, unsigned cols, const std::vector<int32_t>& cells)
{
   ScriptArray* a = static_cast<ScriptArray*>(malloc(sizeof(ScriptArray) + 2 * sizeof(unsigned int) + rows * cols * sizeof(int32_t)));
   a->Release = [](ScriptArray* me) { free(me); };
   a->lengths[0] = rows;
   a->lengths[1] = cols;
   int32_t* d = reinterpret_cast<int32_t*>(&a->lengths[2]);
   for (size_t i = 0; i < size_t(rows) * cols; i++)
      d[i] = i < cells.size() ? cells[i] : 0;
   r->vArray = a;
}

static bool Is(const char* t, const char* name) { return strcmp(t, name) == 0; }

// ---------------------------------------------------------------- the link

class Link
{
public:
   ~Link() { Close(); }

   // One request, one reply ("" when the helper cannot be reached)
   std::string Ask(const std::string& line)
   {
      std::lock_guard<std::mutex> lock(m_mutex);
      if (m_fd < 0 && !Connect())
         return std::string();
      std::string out = line + "\n";
      const char* p = out.c_str();
      size_t left = out.size();
      while (left > 0)
      {
         ssize_t n = write(m_fd, p, left);
         if (n < 0 && errno == EINTR)
            continue;
         if (n <= 0)
         {
            Close();
            return std::string();
         }
         p += n;
         left -= size_t(n);
      }
      std::string reply;
      while (true)
      {
         size_t nl = m_buf.find('\n');
         if (nl != std::string::npos)
         {
            reply = m_buf.substr(0, nl);
            m_buf.erase(0, nl + 1);
            return reply;
         }
         char chunk[4096];
         ssize_t n = read(m_fd, chunk, sizeof(chunk));
         if (n < 0 && errno == EINTR)
            continue;
         if (n <= 0)
         {
            Close();
            return std::string();
         }
         m_buf.append(chunk, size_t(n));
      }
   }

   void Close()
   {
      if (m_fd >= 0)
         close(m_fd);
      m_fd = -1;
      m_buf.clear();
   }

private:
   bool TryConnect()
   {
      const std::string path = SockPath();
      int fd = socket(AF_UNIX, SOCK_STREAM, 0);
      if (fd < 0)
         return false;
      sockaddr_un addr {};
      addr.sun_family = AF_UNIX;
      strncpy(addr.sun_path, path.c_str(), sizeof(addr.sun_path) - 1);
      if (connect(fd, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) != 0)
      {
         close(fd);
         return false;
      }
      // Run waits for the game's link to come up (up to ~21 s, padcontroller's HELLO_S)
      timeval tv { 90, 0 };
      setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
      m_fd = fd;
      return true;
   }

   // ~/.pad-vpx/padvpxd.cmd (install_plugin.sh writes it): the command that
   // starts the helper when it is not up yet
   void StartHelper()
   {
      const std::string cmdFile = Home() + "/.pad-vpx/padvpxd.cmd";
      FILE* f = fopen(cmdFile.c_str(), "r");
      if (!f)
         return;
      char line[2048] = {};
      const bool got = fgets(line, sizeof(line), f) != nullptr;
      fclose(f);
      if (!got)
         return;
      line[strcspn(line, "\r\n")] = 0;
      const std::string cmd = std::string(line) + " >>'" + Home() + "/.pad-vpx/padvpxd.out' 2>&1";
      posix_spawnattr_t attr;
      posix_spawnattr_init(&attr);
#ifdef POSIX_SPAWN_SETSID
      posix_spawnattr_setflags(&attr, POSIX_SPAWN_SETSID);
#endif
      const char* argv[] = { "/bin/sh", "-c", cmd.c_str(), nullptr };
      pid_t pid;
      if (posix_spawn(&pid, "/bin/sh", nullptr, &attr, const_cast<char* const*>(argv), environ) == 0)
         Log("started the helper: %s", line);
      posix_spawnattr_destroy(&attr);
   }

   bool Connect()
   {
      if (TryConnect())
         return true;
      if (!m_started)
      {
         m_started = true;
         StartHelper();
         for (int i = 0; i < 50; i++)          // up to 5 s for it to listen
         {
            usleep(100000);
            if (TryConnect())
               return true;
         }
      }
      return false;
   }

   int m_fd = -1;
   bool m_started = false;
   std::string m_buf;
   std::mutex m_mutex;
};

// ---------------------------------------------------------------- the objects

class Settings
{
public:
   uint32_t AddRef() { return ++m_ref; }
   uint32_t Release() { uint32_t r = --m_ref; if (r == 0) delete this; return r; }
private:
   uint32_t m_ref = 1;
};

class Game
{
public:
   uint32_t AddRef() { return ++m_ref; }
   uint32_t Release() { uint32_t r = --m_ref; if (r == 0) delete this; return r; }
private:
   uint32_t m_ref = 1;
};

class Controller
{
public:
   uint32_t AddRef() { return ++m_ref; }
   uint32_t Release()
   {
      uint32_t r = --m_ref;
      if (r == 0)
         delete this;
      return r;
   }

   // A member the script reached: sent as it is, and the reply turned into
   // the member's declared type
   void Forward(char op, const char* name, const char* const* argTypes, unsigned nArgs,
      const ScriptVariant* args, const char* retType, ScriptVariant* ret)
   {
      std::string line(1, op);
      line += '\t';
      line += name;
      for (unsigned i = 0; i < nArgs; i++)
      {
         const char* t = argTypes[i];
         char num[64];
         line += '\t';
         if (Is(t, "bool"))
            line += args[i].vBool ? "b1" : "b0";
         else if (Is(t, "int"))
            snprintf(num, sizeof(num), "i%d", args[i].vInt), line += num;
         else if (Is(t, "int32"))
            snprintf(num, sizeof(num), "i%d", int(args[i].vInt32)), line += num;
         else if (Is(t, "double"))
            snprintf(num, sizeof(num), "d%.17g", args[i].vDouble), line += num;
         else if (Is(t, "float"))
            snprintf(num, sizeof(num), "d%.9g", double(args[i].vFloat)), line += num;
         else if (Is(t, "string"))
            line += "s" + Escape(args[i].vString.string ? args[i].vString.string : "");
         else
            line += "n";
      }
      const std::string reply = m_link.Ask(line);
      if (reply.empty())
      {
         Fail("PAD.Controller: PAD's helper (padvpxd.py) is not answering. "
              "Start it with: python3 tools/spike2_emu/vpx/padvpxd.py");
         Default(retType, ret);
         return;
      }
      if (reply[0] == '!')
      {
         Fail(Unescape(reply.substr(1)).c_str());
         Default(retType, ret);
         return;
      }
      Fill(reply, retType, ret);
   }

private:
   void Fail(const char* msg)
   {
      Log("%s", msg);
      if (scriptApi)
         scriptApi->OnError(PSC_ERR_FAIL, msg);
   }

   static void Default(const char* t, ScriptVariant* r)
   {
      if (r == nullptr || Is(t, "void"))
         return;
      if (Is(t, "string"))
         SetString(r, "");
      else if (Is(t, "PAD_IntArray2"))
         SetIntArray2(r, 0, 2, {});
      else
         memset(r, 0, sizeof(*r));
   }

   static void Fill(const std::string& v, const char* t, ScriptVariant* r)
   {
      if (r == nullptr || Is(t, "void"))
         return;
      const char kind = v.empty() ? 'n' : v[0];
      const std::string body = v.size() > 1 ? v.substr(1) : std::string();
      if (Is(t, "string"))
      {
         SetString(r, kind == 's' ? Unescape(body) : kind == 'n' ? std::string() : body);
         return;
      }
      if (Is(t, "PAD_IntArray2"))
      {
         unsigned rows = 0, cols = 2;
         std::vector<int32_t> cells;
         if (kind == 'a')
         {
            const size_t colon = body.find(':');
            sscanf(body.c_str(), "%u,%u", &rows, &cols);
            const char* p = colon == std::string::npos ? "" : body.c_str() + colon + 1;
            while (*p)
            {
               char* end;
               long x = strtol(p, &end, 10);
               if (end == p)
                  break;
               cells.push_back(int32_t(x));
               p = *end == ',' ? end + 1 : end;
            }
         }
         SetIntArray2(r, rows, cols, cells);
         return;
      }
      double x = 0;
      if (kind == 'b')
         x = body == "1" ? 1 : 0;
      else if (kind == 'i' || kind == 'd')
         x = strtod(body.c_str(), nullptr);
      if (Is(t, "bool"))
         r->vBool = x != 0;
      else if (Is(t, "int"))
         r->vInt = int(x);
      else if (Is(t, "int32"))
         r->vInt32 = int32_t(x);
      else if (Is(t, "double"))
         r->vDouble = x;
      else if (Is(t, "float"))
         r->vFloat = float(x);
      else
         memset(r, 0, sizeof(*r));
   }

   uint32_t m_ref = 1;
   Link m_link;
};

// ---------------------------------------------------------------- the type library

static ScriptArrayDef intArray2Def = { { "PAD_IntArray2" }, { "int32" }, 2, { 0, 0 } };

static std::vector<ScriptClassMemberDef> ctlMembers, gameMembers, settingsMembers;
static ScriptClassDef* ctlDef = nullptr;
static ScriptClassDef* gameDef = nullptr;
static ScriptClassDef* settingsDef = nullptr;

#define PAD_REFCOUNT(vec, Type) \
   vec.push_back({ { "AddRef" }, { "uint32" }, 0, {}, \
      [](void* me, int, ScriptVariant*, ScriptVariant* r) { uint32_t c = static_cast<Type*>(me)->AddRef(); if (r) r->vUInt32 = c; } }); \
   vec.push_back({ { "Release" }, { "uint32" }, 0, {}, \
      [](void* me, int, ScriptVariant*, ScriptVariant* r) { uint32_t c = static_cast<Type*>(me)->Release(); if (r) r->vUInt32 = c; } });

// One forwarded member: op 'G' (read / call) or 'P' (write), its return type,
// its name, its argument count, then its argument types, each with a comma
#define PAD_FWD(op_, rt_, nm_, n_, ...) \
   { \
      static const char* const T[] = { __VA_ARGS__ nullptr }; \
      ScriptClassMemberDef d {}; \
      d.name = { #nm_ }; \
      d.type = { #rt_ }; \
      d.nArgs = n_; \
      for (unsigned i = 0; i < n_; i++) \
         d.callArgType[i] = { T[i] }; \
      d.Call = [](void* me, int, ScriptVariant* a, ScriptVariant* r) { \
         static_cast<Controller*>(me)->Forward(op_, #nm_, T, n_, a, #rt_, r); }; \
      ctlMembers.push_back(d); \
   }

#define PAD_R(t_, nm_) PAD_FWD('G', t_, nm_, 0, )
#define PAD_W(t_, nm_) PAD_FWD('P', void, nm_, 1, #t_, )
#define PAD_RW(t_, nm_) PAD_R(t_, nm_) PAD_W(t_, nm_)
#define PAD_R1(t_, nm_, a1_) PAD_FWD('G', t_, nm_, 1, #a1_, )
#define PAD_W1(t_, nm_, a1_) PAD_FWD('P', void, nm_, 2, #a1_, #t_, )
#define PAD_RW1(t_, nm_, a1_) PAD_R1(t_, nm_, a1_) PAD_W1(t_, nm_, a1_)

static ScriptClassDef* MakeClass(const char* name, std::vector<ScriptClassMemberDef>& members, void* (MSGPIAPI* create)())
{
   ScriptClassDef* c = static_cast<ScriptClassDef*>(malloc(sizeof(ScriptClassDef) + members.size() * sizeof(ScriptClassMemberDef)));
   c->name = { name, 0 };
   c->CreateObject = create;
   c->nMembers = unsigned(members.size());
   for (size_t i = 0; i < members.size(); i++)
      c->members[i] = members[i];
   return c;
}

static void BuildTypes()
{
   // Controller.Games(name).Settings.Value(key): core.vbs's volume keys. The
   // game's own sound plays in PAD's emulator, so these hold nothing.
   settingsMembers.clear();
   PAD_REFCOUNT(settingsMembers, Settings)
   settingsMembers.push_back({ { "Value" }, { "int32" }, 1, { { "string" } },
      [](void*, int, ScriptVariant*, ScriptVariant* r) { if (r) r->vInt32 = 0; } });
   settingsMembers.push_back({ { "Value" }, { "void" }, 2, { { "string" }, { "int32" } },
      [](void*, int, ScriptVariant*, ScriptVariant*) { } });
   settingsDef = MakeClass("PAD_Settings", settingsMembers, nullptr);

   gameMembers.clear();
   PAD_REFCOUNT(gameMembers, Game)
   gameMembers.push_back({ { "Settings" }, { "PAD_Settings" }, 0, {},
      [](void*, int, ScriptVariant*, ScriptVariant* r) { if (r) r->vObject = new Settings(); } });
   gameDef = MakeClass("PAD_Game", gameMembers, nullptr);

   ctlMembers.clear();
   PAD_REFCOUNT(ctlMembers, Controller)
   // Overall setup
   PAD_R(string, Version)
   PAD_RW(string, GameName)
   PAD_R(string, ROMName)
   PAD_RW(string, SplashInfoLine)
   PAD_RW(bool, HandleKeyboard)
   PAD_RW(int32, HandleMechanics)
   PAD_RW1(int32, SolMask, int)
   // Run / Pause / Stop
   PAD_FWD('G', void, Run, 0, )
   PAD_FWD('G', void, Run, 1, "int32", )
   PAD_FWD('G', void, Run, 2, "int32", "int", )
   PAD_FWD('G', void, Stop, 0, )
   PAD_W(double, TimeFence)
   PAD_R(bool, Running)
   PAD_RW(bool, Pause)
   PAD_RW(bool, Hidden)
   // The machine
   PAD_RW1(bool, Switch, int)
   PAD_W1(int32, Mech, int)
   PAD_R1(int32, GetMech, int)
   PAD_R1(int32, Lamp, int)
   PAD_R1(int32, Solenoid, int)
   PAD_R1(int32, GIString, int)
   PAD_RW1(int32, Dip, int)
   PAD_R(PAD_IntArray2, ChangedLamps)
   PAD_R(PAD_IntArray2, ChangedSolenoids)
   PAD_R(PAD_IntArray2, ChangedGIStrings)
   PAD_R(PAD_IntArray2, ChangedNVRAM)
   PAD_R(PAD_IntArray2, NewSoundCommands)
   PAD_FWD('G', PAD_IntArray2, ChangedLEDs, 2, "int", "int", )
   PAD_FWD('G', PAD_IntArray2, ChangedLEDs, 3, "int", "int", "int", )
   PAD_FWD('G', PAD_IntArray2, ChangedLEDs, 4, "int", "int", "int", "int", )
   PAD_R(int, RawDmdWidth)
   PAD_R(int, RawDmdHeight)
   // Kept for old scripts
   PAD_RW(bool, DoubleSize)
   PAD_RW(bool, LockDisplay)
   PAD_RW(bool, ShowFrame)
   PAD_RW(bool, ShowDMDOnly)
   PAD_RW(bool, ShowTitle)
   PAD_RW(int, FastFrames)
   PAD_RW(bool, IgnoreRomCrc)
   PAD_RW(bool, CabinetMode)
   PAD_RW(int, SoundMode)
   // PAD's own (PADSPIKE2.vbs)
   PAD_R(string, PadStatus)
   PAD_W(string, PadNote)
   PAD_FWD('G', bool, PadDOFInit, 2, "string", "string", )
   PAD_FWD('G', void, PadDOF, 3, "string", "int32", "int32", )
   PAD_FWD('G', void, PadDOFFinish, 0, )
   PAD_FWD('G', void, PadB2SFinish, 0, )
   // answered here
   ctlMembers.push_back({ { "Games" }, { "PAD_Game" }, 1, { { "string" } },
      [](void*, int, ScriptVariant*, ScriptVariant* r) { if (r) r->vObject = new Game(); } });
   ctlMembers.push_back({ { "ShowOptsDialog" }, { "void" }, 0, {}, [](void*, int, ScriptVariant*, ScriptVariant*) { } });
   ctlMembers.push_back({ { "ShowOptsDialog" }, { "void" }, 1, { { "int32" } }, [](void*, int, ScriptVariant*, ScriptVariant*) { } });
   ctlDef = MakeClass("PAD_Controller", ctlMembers, []() -> void* { return new Controller(); });
}

} // namespace PAD

using namespace PAD;

MSGPI_EXPORT void MSGPIAPI PADPluginLoad(const uint32_t sessionId, const MsgPluginAPI* api)
{
   msgApi = api;
   endpointId = sessionId;
   getScriptApiMsgId = msgApi->GetMsgID(SCRIPTPI_NAMESPACE, SCRIPTPI_MSG_GET_API);
   msgApi->BroadcastMsg(endpointId, getScriptApiMsgId, &scriptApi);
   if (scriptApi == nullptr)
   {
      Log("this Visual Pinball has no scripting API for plugins");
      return;
   }
   BuildTypes();
   scriptApi->RegisterScriptArrayType(&intArray2Def);
   scriptApi->RegisterScriptClass(settingsDef);
   scriptApi->RegisterScriptClass(gameDef);
   scriptApi->RegisterScriptClass(ctlDef);
   scriptApi->SubmitTypeLibrary(endpointId);
   scriptApi->SetCOMObjectOverride("PAD.Controller", ctlDef);
   Log("loaded: CreateObject(\"PAD.Controller\") talks to %s", SockPath().c_str());
}

MSGPI_EXPORT void MSGPIAPI PADPluginUnload()
{
   if (scriptApi)
   {
      scriptApi->SetCOMObjectOverride("PAD.Controller", nullptr);
      scriptApi->UnregisterScriptClass(ctlDef);
      scriptApi->UnregisterScriptClass(gameDef);
      scriptApi->UnregisterScriptClass(settingsDef);
      scriptApi->UnregisterScriptArrayType(&intArray2Def);
   }
   free(ctlDef);
   free(gameDef);
   free(settingsDef);
   ctlDef = gameDef = settingsDef = nullptr;
   if (msgApi)
      msgApi->ReleaseMsgID(getScriptApiMsgId);
   scriptApi = nullptr;
   msgApi = nullptr;
}
