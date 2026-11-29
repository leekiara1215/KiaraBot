// Minimal composition host for an unchanged, verified Tencent QQ framework.
// Build this at release time; the user's installation never invokes a compiler.
#include <dlfcn.h>
#include <stdio.h>

int main(int argc, char** argv) {
  if (argc != 3 || argv[1][0] != '/' || argv[2][0] != '/') {
    fputs("KIARABOT_QQ_HOST_ARGUMENTS\n", stderr);
    return 64;
  }
  void* framework = dlopen(argv[1], RTLD_NOW | RTLD_GLOBAL);
  if (framework == NULL) {
    fputs("KIARABOT_QQ_FRAMEWORK_LOAD_FAILED\n", stderr);
    return 65;
  }
  // Electron's C entry initializes ICU/V8 before entering its bundled Node.
  // Calling node::Start directly skips required Chromium initialization.
  int (*entry)(int, char**) =
      (int (*)(int, char**))dlsym(framework, "ElectronInitializeICUandStartNode");
  if (entry == NULL) {
    fputs("KIARABOT_QQ_NODE_ENTRY_MISSING\n", stderr);
    return 66;
  }
  char* arguments[] = {argv[0], argv[2], NULL};
  return entry(2, arguments);
}
