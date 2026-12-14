/* SafeSOP.exe: one-click launcher for SafeSOP Auditor.
 *
 * Put it in the SafeSOP-Auditor folder (next to desktop.py) and double-click it. It
 *   1. finds Python (the folder's .venv, then the py launcher, then python on PATH),
 *   2. on first run installs the packages in requirements.txt (in a console window that shows progress),
 *   3. opens SafeSOP in its own window (desktop.py) without a console window,
 *      or, if the window component (pywebview) cannot be installed, runs app.py and opens the browser.
 */
#define WIN32_LEAN_AND_MEAN
#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <shellapi.h>
#include <wchar.h>

#define TITLE L"SafeSOP Auditor"
#define BROWSER_PORT 8765

static wchar_t g_dir[MAX_PATH];
static wchar_t g_gui[MAX_PATH];      /* windowless interpreter: pythonw.exe or pyw.exe */
static wchar_t g_con[MAX_PATH];      /* console interpreter: python.exe or py.exe */
static const wchar_t *g_prefix = L""; /* "-3 " for the py launcher */

static BOOL file_exists(const wchar_t *path) {
    DWORD a = GetFileAttributesW(path);
    return a != INVALID_FILE_ATTRIBUTES && !(a & FILE_ATTRIBUTE_DIRECTORY);
}

static BOOL on_path(const wchar_t *name, wchar_t *out) {
    return SearchPathW(NULL, name, NULL, MAX_PATH, out, NULL) > 0;
}

/* Run "exe" args; returns the exit code when wait is set, 0 when the process started, -1 on failure. */
static int run(const wchar_t *exe, const wchar_t *args, DWORD flags, WORD show, BOOL wait) {
    wchar_t cmd[4096];
    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    DWORD code = 0;
    _snwprintf(cmd, 4096, L"\"%ls\" %ls", exe, args);
    cmd[4095] = 0;
    ZeroMemory(&si, sizeof si);
    si.cb = sizeof si;
    si.dwFlags = STARTF_USESHOWWINDOW;
    si.wShowWindow = show;
    if (!CreateProcessW(NULL, cmd, NULL, NULL, FALSE, flags, NULL, g_dir, &si, &pi))
        return -1;
    if (wait) {
        WaitForSingleObject(pi.hProcess, INFINITE);
        GetExitCodeProcess(pi.hProcess, &code);
    }
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return wait ? (int)code : 0;
}

static BOOL find_python(void) {
    wchar_t a[MAX_PATH], b[MAX_PATH];
    _snwprintf(a, MAX_PATH, L"%ls\\.venv\\Scripts\\pythonw.exe", g_dir);
    _snwprintf(b, MAX_PATH, L"%ls\\.venv\\Scripts\\python.exe", g_dir);
    if (file_exists(a) && file_exists(b)) {
        wcscpy(g_gui, a); wcscpy(g_con, b); g_prefix = L""; return TRUE;
    }
    if (on_path(L"pyw.exe", a) && on_path(L"py.exe", b)) {
        wcscpy(g_gui, a); wcscpy(g_con, b); g_prefix = L"-3 ";
        /* the py launcher exists but may have no Python 3 behind it */
        if (run(g_gui, L"-3 -c \"import sys\"", 0, SW_HIDE, TRUE) == 0) return TRUE;
    }
    if (on_path(L"pythonw.exe", a) && on_path(L"python.exe", b)) {
        wcscpy(g_gui, a); wcscpy(g_con, b); g_prefix = L"";
        if (run(g_gui, L"-c \"import sys\"", 0, SW_HIDE, TRUE) == 0) return TRUE;
    }
    return FALSE;
}

static BOOL has_modules(BOOL with_window) {
    wchar_t args[512];
    _snwprintf(args, 512, L"%ls-c \"import sys; assert sys.version_info >= (3, 10); "
                          L"import flask, torch, transformers, safetensors, docx, pypdf%ls\"",
               g_prefix, with_window ? L", webview" : L"");
    return run(g_gui, args, 0, SW_HIDE, TRUE) == 0;
}

/* pip in a visible console; on failure the console stays open so the error can be read. */
static void pip_install(const wchar_t *what, const wchar_t *banner) {
    wchar_t cmdexe[MAX_PATH], args[2048];
    GetEnvironmentVariableW(L"ComSpec", cmdexe, MAX_PATH);
    if (!cmdexe[0]) wcscpy(cmdexe, L"C:\\Windows\\System32\\cmd.exe");
    _snwprintf(args, 2048,
               L"/s /c \"chcp 65001 >nul & title SafeSOP - %ls & echo %ls & echo. & "
               L"\"%ls\" %ls-m pip install --disable-pip-version-check %ls || "
               L"(echo. & echo 安装失败 / Install failed. 请把这个窗口截图发给 Eddie。 & pause)\"",
               banner, banner, g_con, g_prefix, what);
    run(cmdexe, args, CREATE_NEW_CONSOLE, SW_SHOWNORMAL, TRUE);
}

static BOOL port_open(int port) {
    SOCKET s = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    struct sockaddr_in addr;
    BOOL ok;
    if (s == INVALID_SOCKET) return FALSE;
    ZeroMemory(&addr, sizeof addr);
    addr.sin_family = AF_INET;
    addr.sin_port = htons((u_short)port);
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    ok = connect(s, (struct sockaddr *)&addr, sizeof addr) == 0;
    closesocket(s);
    return ok;
}

static int browser_mode(void) {
    wchar_t args[256], url[64];
    WSADATA wsa;
    int i;
    _snwprintf(url, 64, L"http://127.0.0.1:%d/", BROWSER_PORT);
    WSAStartup(MAKEWORD(2, 2), &wsa);
    if (!port_open(BROWSER_PORT)) {
        _snwprintf(args, 256, L"%lsapp.py --port %d", g_prefix, BROWSER_PORT);
        if (run(g_con, args, CREATE_NEW_CONSOLE, SW_SHOWMINNOACTIVE, FALSE) != 0) {
            MessageBoxW(NULL, L"无法启动 app.py。", TITLE, MB_ICONERROR);
            return 1;
        }
        /* the first start downloads the base model: wait up to 20 minutes */
        for (i = 0; i < 2400 && !port_open(BROWSER_PORT); i++) Sleep(500);
    }
    if (!port_open(BROWSER_PORT)) {
        MessageBoxW(NULL, L"SafeSOP 的本地服务没有启动。请打开任务栏里最小化的黑色窗口，查看报错并截图发给 Eddie。",
                    TITLE, MB_ICONERROR);
        return 1;
    }
    ShellExecuteW(NULL, L"open", url, NULL, NULL, SW_SHOWNORMAL);
    return 0;
}

int WINAPI wWinMain(HINSTANCE inst, HINSTANCE prev, PWSTR cmdline, int show) {
    wchar_t path[MAX_PATH], *slash;
    BOOL full, basic;
    (void)inst; (void)prev; (void)cmdline; (void)show;

    GetModuleFileNameW(NULL, g_dir, MAX_PATH);
    slash = wcsrchr(g_dir, L'\\');
    if (slash) *slash = 0;
    SetCurrentDirectoryW(g_dir);

    _snwprintf(path, MAX_PATH, L"%ls\\desktop.py", g_dir);
    if (!file_exists(path)) {
        MessageBoxW(NULL, L"SafeSOP.exe 要放在 SafeSOP-Auditor 文件夹里，和 desktop.py、app.py 在同一层。",
                    TITLE, MB_ICONERROR);
        return 1;
    }

    if (!find_python()) {
        if (MessageBoxW(NULL, L"没有找到 Python 3.10 或更新版本。\n\n"
                              L"请先安装 Python，安装时勾选 \"Add python.exe to PATH\"，装好后再双击 SafeSOP.exe。\n\n"
                              L"现在打开 Python 下载页面吗？",
                        TITLE, MB_ICONWARNING | MB_YESNO) == IDYES)
            ShellExecuteW(NULL, L"open", L"https://www.python.org/downloads/windows/", NULL, NULL, SW_SHOWNORMAL);
        return 1;
    }

    full = has_modules(TRUE);
    basic = full || has_modules(FALSE);
    if (!basic) {
        if (MessageBoxW(NULL, L"第一次运行需要安装 SafeSOP 的依赖（torch、transformers 等，约几百 MB）。\n\n"
                              L"需要联网，大约 5–15 分钟。安装时会打开一个黑色窗口显示进度，装完会自动关闭。\n\n"
                              L"现在安装吗？",
                        TITLE, MB_ICONINFORMATION | MB_YESNO) != IDYES)
            return 0;
        pip_install(L"-r requirements.txt", L"正在安装 SafeSOP 依赖，请保持联网 ...");
        full = has_modules(TRUE);
        basic = full || has_modules(FALSE);
        if (!basic) {
            pip_install(L"flask torch transformers safetensors python-docx pypdf",
                        L"改为安装不含独立窗口组件的依赖 ...");
            basic = has_modules(FALSE);
        }
        if (!basic) {
            MessageBoxW(NULL, L"依赖没有装好。请把安装窗口里的报错截图发给 Eddie。", TITLE, MB_ICONERROR);
            return 1;
        }
    } else if (!full) {
        /* everything but the window component: try it once, quietly fall back to the browser */
        wchar_t args[256];
        _snwprintf(args, 256, L"%ls-m pip install --disable-pip-version-check pywebview", g_prefix);
        run(g_con, args, CREATE_NO_WINDOW, SW_HIDE, TRUE);
        full = has_modules(TRUE);
    }

    if (full) {
        wchar_t args[64];
        _snwprintf(args, 64, L"%lsdesktop.py", g_prefix);
        if (run(g_gui, args, 0, SW_SHOWNORMAL, FALSE) != 0) {
            MessageBoxW(NULL, L"无法启动 desktop.py。", TITLE, MB_ICONERROR);
            return 1;
        }
        return 0;
    }
    return browser_mode();
}
