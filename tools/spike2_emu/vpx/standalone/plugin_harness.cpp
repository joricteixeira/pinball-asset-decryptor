// plugin_harness.cpp - load the PAD plugin the way Visual Pinball does and
// drive "PAD.Controller" from the command line, with no Visual Pinball.
//
//   plugin_harness <plugin.dylib> <call>...
//
// A call is "<Member>/<nargs>[=<arg>,...]", each arg typed as on padvpxd's
// wire (b1, i1036, d0.5, sfoo); one line is printed per call: the returned
// value, or "error: ..." when the member reported one; "sleep/<ms>" waits. Used by
// tests/test_vpx_mac_link.py.

#include "plugins/MsgPlugin.h"
#include "plugins/ScriptablePlugin.h"

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <dlfcn.h>
#include <unistd.h>
#include <string>
#include <vector>

static ScriptablePluginAPI scriptApi {};
static const ScriptClassDef* padClass = nullptr;
static std::string lastError;

static unsigned int MSGPIAPI GetMsgID(const char*, const char* name) { return strcmp(name, SCRIPTPI_MSG_GET_API) == 0 ? 7 : 1; }
static void MSGPIAPI BroadcastMsg(const uint32_t, const unsigned int msgId, void* data)
{
   if (msgId == 7)
      *static_cast<ScriptablePluginAPI**>(data) = &scriptApi;
}
static void MSGPIAPI ReleaseMsgID(const unsigned int) { }

int main(int argc, char** argv)
{
   if (argc < 2)
   {
      fprintf(stderr, "usage: plugin_harness <plugin> <call>...\n");
      return 2;
   }
   scriptApi.RegisterScriptClass = [](ScriptClassDef*) { };
   scriptApi.RegisterScriptArrayType = [](ScriptArrayDef*) { };
   scriptApi.SubmitTypeLibrary = [](const unsigned int) { };
   scriptApi.UnregisterScriptClass = [](ScriptClassDef*) { };
   scriptApi.UnregisterScriptArrayType = [](ScriptArrayDef*) { };
   scriptApi.OnError = [](unsigned int, const char* msg) { lastError = msg; };
   scriptApi.SetCOMObjectOverride = [](const char* name, const ScriptClassDef* def) {
      if (strcmp(name, "PAD.Controller") == 0)
         padClass = def;
   };
   MsgPluginAPI api {};
   api.GetMsgID = GetMsgID;
   api.BroadcastMsg = BroadcastMsg;
   api.ReleaseMsgID = ReleaseMsgID;

   void* lib = dlopen(argv[1], RTLD_NOW);
   if (!lib)
   {
      fprintf(stderr, "dlopen: %s\n", dlerror());
      return 1;
   }
   auto load = reinterpret_cast<void (*)(uint32_t, const MsgPluginAPI*)>(dlsym(lib, "PADPluginLoad"));
   auto unload = reinterpret_cast<void (*)()>(dlsym(lib, "PADPluginUnload"));
   if (!load || !unload)
   {
      fprintf(stderr, "no PADPluginLoad / PADPluginUnload\n");
      return 1;
   }
   load(1, &api);
   if (!padClass || !padClass->CreateObject)
   {
      fprintf(stderr, "PAD.Controller was not claimed\n");
      return 1;
   }
   printf("claimed %s with %u members\n", padClass->name.name, padClass->nMembers);
   void* obj = padClass->CreateObject();

   for (int i = 2; i < argc; i++)
   {
      std::string call = argv[i];
      std::string head = call.substr(0, call.find('='));
      std::string rest = call.find('=') == std::string::npos ? "" : call.substr(call.find('=') + 1);
      std::string name = head.substr(0, head.find('/'));
      unsigned n = unsigned(atoi(head.substr(head.find('/') + 1).c_str()));
      if (name == "sleep")               // sleep/<ms>: give the bridge's poll a moment
      {
         usleep(n * 1000);
         continue;
      }
      const ScriptClassMemberDef* m = nullptr;
      for (unsigned k = 0; k < padClass->nMembers; k++)
      {
         const ScriptClassMemberDef& d = padClass->members[k];
         if (strcmp(d.name.name, name.c_str()) == 0 && d.nArgs == n)
         {
            // a write and a read of one name with the same count: the call's
            // last argument says which (a value to write is given as "=...")
            m = &d;
            if (strcmp(d.type.name, "void") == 0 || n == 0)
               break;
         }
      }
      if (!m)
      {
         printf("%s: no such member\n", head.c_str());
         continue;
      }
      std::vector<ScriptVariant> args(n);
      std::vector<std::string> strs;
      size_t pos = 0;
      for (unsigned k = 0; k < n; k++)
      {
         size_t comma = rest.find(',', pos);
         std::string tok = rest.substr(pos, comma == std::string::npos ? std::string::npos : comma - pos);
         pos = comma == std::string::npos ? rest.size() : comma + 1;
         memset(&args[k], 0, sizeof(ScriptVariant));
         const char* t = m->callArgType[k].name;
         std::string body = tok.size() > 1 ? tok.substr(1) : "";
         if (strcmp(t, "bool") == 0) args[k].vBool = body == "1";
         else if (strcmp(t, "int") == 0) args[k].vInt = atoi(body.c_str());
         else if (strcmp(t, "int32") == 0) args[k].vInt32 = atoi(body.c_str());
         else if (strcmp(t, "double") == 0) args[k].vDouble = atof(body.c_str());
         else if (strcmp(t, "string") == 0)
         {
            strs.push_back(body);
            args[k].vString = { nullptr, const_cast<char*>(strs.back().c_str()) };
         }
      }
      ScriptVariant ret;
      memset(&ret, 0, sizeof(ret));
      lastError.clear();
      m->Call(obj, 0, args.data(), &ret);
      if (!lastError.empty())
      {
         printf("%s: error: %s\n", head.c_str(), lastError.c_str());
         continue;
      }
      const char* rt = m->type.name;
      if (strcmp(rt, "void") == 0) printf("%s: ok\n", head.c_str());
      else if (strcmp(rt, "bool") == 0) printf("%s: %d\n", head.c_str(), ret.vBool ? 1 : 0);
      else if (strcmp(rt, "int") == 0 || strcmp(rt, "int32") == 0) printf("%s: %d\n", head.c_str(), ret.vInt32);
      else if (strcmp(rt, "string") == 0)
      {
         printf("%s: %s\n", head.c_str(), ret.vString.string ? ret.vString.string : "");
         if (ret.vString.Release) ret.vString.Release(&ret.vString);
      }
      else if (strcmp(rt, "PAD_IntArray2") == 0)
      {
         ScriptArray* a = ret.vArray;
         int32_t* d = reinterpret_cast<int32_t*>(&a->lengths[2]);
         printf("%s: %ux%u", head.c_str(), a->lengths[0], a->lengths[1]);
         for (unsigned k = 0; k < a->lengths[0] * a->lengths[1]; k++)
            printf("%s%d", k ? "," : " ", d[k]);
         printf("\n");
         a->Release(a);
      }
      else printf("%s: (%s)\n", head.c_str(), rt);
      fflush(stdout);
   }
   for (unsigned k = 0; k < padClass->nMembers; k++)
      if (strcmp(padClass->members[k].name.name, "Release") == 0)
         padClass->members[k].Call(obj, 0, nullptr, nullptr);
   unload();
   return 0;
}
