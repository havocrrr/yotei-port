"""Set up, build and assemble the Yotei port on Windows.

  python scripts/yotei.py setup          clone AnyPS5 and Kyty at the base commits, apply patches/
  python scripts/yotei.py build          build both (anyps5 or kyty after it builds only that one)
  python scripts/yotei.py game <dump>    make run\\ from your own decrypted dump (the dump is only read)

Then start run\\run.cmd. Tools are taken from PATH, or from toolchain\\{llvm,mingw64,glslang}\\bin and
toolchain\\ninja. YOTEI_VCVARS names vcvars64.bat if Visual Studio is not where vswhere finds it.
The run folder layout and forwarder shims follow AstroHybrid's make_run_hybrid.py (GPL-2.0).
"""
import os
import pathlib
import re
import shutil
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import unwrap_self  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[1]
UP, BUILD, RUN, TOOLS = ROOT / "upstream", ROOT / "build", ROOT / "run", ROOT / "toolchain"
SOURCES = {
    "anyps5": ("https://github.com/boykopovar/AnyPS5.git", "319621ba2e"),
    "kyty": ("https://github.com/Jetsku/KytyPS5.git", "744705ee"),
}
SHIMS = ("libSceAgc.prx", "libSceAgcDriver.prx", "libSceVideoOut.prx")
# AnyPS5's HDR calls: libSceSystemService imports them from libSceAgcDriver, libAstroHybridHost exports them.
HOST_FORWARDS = {"libSceAgcDriver.prx": {"doCCHPPfxkI": "astrohybrid_host.AstroHybridHostHdr_nid_no_patch",
                                         "KMphJjTcNgk": "astrohybrid_host.AstroHybridNoteReportedToneMapPeak_nid_no_patch"}}

os.environ["PATH"] = os.pathsep.join([str(p) for p in (TOOLS / "mingw64/bin", TOOLS / "llvm/bin", TOOLS / "ninja", TOOLS / "glslang/bin")
                                      if p.is_dir()] + [os.environ["PATH"]])

# Both builds download FFmpeg. The CMake inside WinLibs has no CA bundle of its own: use the one from Git for Windows.
for bundle in pathlib.Path(r"C:\Program Files\Git").glob("*64/etc/ssl/certs/ca-bundle.crt"):
    os.environ.setdefault("SSL_CERT_FILE", str(bundle))


def run(*command, **options):
    print(">", *command, flush=True)
    subprocess.run([str(c) for c in command], check=True, **options)


def tool(name):
    found = shutil.which(name)
    if not found:
        sys.exit(f"{name} not found: add it to PATH or toolchain\\ (see CONTRIBUTING.md)")
    return pathlib.Path(found)


def setup():
    for name, (url, base) in SOURCES.items():
        source = UP / name
        if source.exists():
            print(f"{source} exists: left as it is")
            continue
        run("git", "clone", "--filter=blob:none", "--no-checkout", url, source)
        git = ("git", "-C", source, "-c", "user.name=yotei", "-c", "user.email=yotei@localhost")
        run(*git, "checkout", "-q", "-b", "yotei", base)
        run(*git, "submodule", "update", "--init", "--recursive", "--jobs", "8")
        run(*git, "am", "-q", *sorted((ROOT / "patches" / name).glob("*.patch")))


def vcvars():
    if "YOTEI_VCVARS" in os.environ:
        return os.environ["YOTEI_VCVARS"]
    vswhere = pathlib.Path(os.environ["ProgramFiles(x86)"]) / "Microsoft Visual Studio/Installer/vswhere.exe"
    path = subprocess.run([str(vswhere), "-latest", "-products", "*", "-find", r"VC\Auxiliary\Build\vcvars64.bat"],
                          capture_output=True, text=True).stdout.strip() if vswhere.exists() else ""
    return path or sys.exit("vcvars64.bat not found: install the Visual Studio 2022 C++ build tools or set YOTEI_VCVARS")


def build_anyps5():
    run("cmake", "-S", UP / "anyps5", "-B", BUILD / "anyps5", "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Release",
        f"-DCMAKE_C_COMPILER={tool('gcc').as_posix()}", f"-DCMAKE_CXX_COMPILER={tool('g++').as_posix()}",
        f"-DPython3_EXECUTABLE={pathlib.Path(sys.executable).as_posix()}")
    run("cmake", "--build", BUILD / "anyps5", "--target", "relinker", "libs")


def build_kyty():
    clang, bat = tool("clang-cl"), vcvars()
    shutil.which("glslangValidator") or tool("glslang")
    output = subprocess.run(f'cmd /s /c ""{bat}" >nul && set"', capture_output=True, text=True, check=True).stdout
    env = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
    path_key = next((k for k in env if k.upper() == "PATH"), "PATH")
    env |= {path_key: f"{clang.parent}{os.pathsep}{env.get(path_key, '')}", "YOTEI_LLVM_BIN": str(clang.parent), "YOTEI_VCVARS": bat}
    run("cmake", "-S", UP / "kyty", "-B", BUILD / "kyty", "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Release",
        f"-DCMAKE_C_COMPILER={clang.as_posix()}", f"-DCMAKE_CXX_COMPILER={clang.as_posix()}", "-DKYTY_BUILD_LAUNCHER=OFF",
        f"-DPython3_EXECUTABLE={pathlib.Path(sys.executable).as_posix()}", env=env)
    run("cmake", "--build", BUILD / "kyty", "--target", "kyty_emulator", env=env)
    run(sys.executable, "tools/hybrid/build_kyty_gpu.py", BUILD / "kyty", BUILD / "kyty_gpu", cwd=UP / "kyty", env=env)


def build_shim(library, nids):
    """A forwarder DLL: every NID of the library resolves to kyty_gpu.dll."""
    work = BUILD / "shims"
    work.mkdir(exist_ok=True)
    empty, obj, definition = work / "empty.c", work / "empty.obj", work / (library + ".def")
    empty.write_text("int yotei_shim;\n", encoding="ascii")
    run(tool("clang-cl"), "/nologo", "/c", f"/Fo{obj}", empty)
    exports = {n: f"kyty_gpu.{n}" for n in nids} | HOST_FORWARDS.get(library, {})
    definition.write_text(f"LIBRARY {library}\nEXPORTS\n" + "".join(f'    "{n}" = {t}\n' for n, t in exports.items()), encoding="ascii")
    run(tool("lld-link"), "/NOLOGO", "/DLL", "/NOENTRY", "/MACHINE:X64", f"/DEF:{definition}",
        f"/OUT:{RUN / 'libs' / library}", f"/IMPLIB:{work / (library + '.lib')}", obj)


def game(dump):
    dump = pathlib.Path(dump).resolve()
    if not (dump / "eboot.bin").is_file():
        sys.exit(f"not a game dump (no eboot.bin): {dump}")
    if RUN == dump or dump in RUN.parents or RUN in dump.parents:
        sys.exit("the run folder must not overlap the dump")
    (RUN / "libs").mkdir(parents=True, exist_ok=True)
    app0 = RUN / "app0"
    if not app0.exists():
        # Low label first, junction second: the label must never reach the dump.
        run("icacls", RUN, "/grant", f"{os.environ['USERNAME']}:(OI)(CI)F", "/q")
        run("icacls", RUN, "/setintegritylevel", "(OI)(CI)low", "/q")
        run("cmd", "/c", "mklink", "/J", app0, dump)
    elif app0.resolve() != dump:
        sys.exit(f"{app0} points at another dump: {app0.resolve()}")
    elf = BUILD / "eboot.elf"
    elf.write_bytes(unwrap_self.unwrap((dump / "eboot.bin").read_bytes())[0])
    exe = RUN / "GhostOfYotei.exe"
    run(BUILD / "anyps5/core/relinker/relinker.exe", "--windows", "--windows-gui", "--to-intel", "--registry",
        "--sce-module-path", dump, elf, exe)
    libs = BUILD / "anyps5/core/libs/libs"
    for item in libs.glob("*.prx"):
        if item.name not in SHIMS:
            shutil.copyfile(item, RUN / "libs" / item.name)
    shutil.copyfile(libs / "libAstroHybridHost.prx", RUN / "astrohybrid_host.dll")
    shutil.copyfile(BUILD / "kyty_gpu/kyty_gpu.dll", RUN / "kyty_gpu.dll")
    for name in ("libgcc_s_seh-1.dll", "libstdc++-6.dll", "libwinpthread-1.dll"):
        shutil.copyfile(tool("gcc").parent / name, RUN / name)  # beside the exe: copies on PATH must lose
    nids = re.findall(r'KYTY_GPU_NID\(\d+, "([^"]+)", "([^"]+)"', (UP / "kyty/src/hybrid/kytyGpuNids.inc").read_text(encoding="utf-8"))
    for library in SHIMS:
        build_shim(library, [nid for nid, owner in nids if owner == library])
    shutil.copyfile(ROOT / "scripts/run.cmd", RUN / "run.cmd")
    run("icacls", exe, "/setintegritylevel", "low", "/q")
    print(f"ready: {RUN / 'run.cmd'}")


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["setup"]:
            setup()
        case ["build"]:
            build_anyps5()
            build_kyty()
        case ["build", "anyps5"]:
            build_anyps5()
        case ["build", "kyty"]:
            build_kyty()
        case ["game", dump]:
            game(dump)
        case _:
            sys.exit(__doc__)
