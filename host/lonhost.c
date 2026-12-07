/*
 * lonhost.c - minimal standalone host for LegendsOfNorrath.dll
 *
 * Plays the role the EQ / EQ2 / SWG client (or SOE's standalone wrapper)
 * used to: owns a real window, runs the frame loop, composites the game's
 * off-screen Qt windows into it, and forwards mouse and keyboard input.
 *
 * Build (32-bit!):  see Makefile.  Put LoNHost.exe in the client folder.
 * Run:   wine LoNHost.exe [--lang=en] [other game options]
 * Log:   lonhost.log next to the exe (or --log=FILE, a host-only option).
 *        F12 writes the visible Qt widget tree to the log.
 *        F11 makes the opponent concede the current game (testing wins).
 * TLS:   --tls-pin=SHA256 (self-signed server certificate) or --tls (CA-signed,
 *        checked against the --server= name) wraps every server connection
 *        in TLS (tls.c).  Host-only options, not passed to the game.
 */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <windowsx.h>
#include <stdio.h>
#include <stdlib.h>
#include <stdarg.h>
#include <string.h>
#include "lon_api.h"
#include "tls.h"

/* ------------------------------------------------------------------------ */
/* Logging                                                                   */
/* ------------------------------------------------------------------------ */
static FILE *g_log;

static void logf_(const char *fmt, ...)
{
    va_list ap;
    if (!g_log) return;
    va_start(ap, fmt);
    vfprintf(g_log, fmt, ap);
    va_end(ap);
    fputc('\n', g_log);
    fflush(g_log);
}
#define LOG(...) logf_(__VA_ARGS__)
static void install_trace_hooks(HMODULE game);

/* ------------------------------------------------------------------------ */
/* Game DLL entry points                                                     */
/* ------------------------------------------------------------------------ */
static PFN_Initialize            pInitialize;
static PFN_RunFrame              pRunFrame;
static PFN_Shutdown              pShutdown;
static PFN_GetWindows            pGetWindows;
static PFN_GetWindowRepaintRects pGetWindowRepaintRects;
static PFN_GetWindowSurfaceData  pGetWindowSurfaceData;
static PFN_GetCurrentCursor      pGetCurrentCursor;
static PFN_OnMouseEvent          pOnMouseEvent;
static PFN_OnMouseWheelEvent     pOnMouseWheelEvent;
static PFN_OnKeyEvent            pOnKeyEvent;
static PFN_OnFocus               pOnFocus;

/* A few QWidget members from the (SOE-patched) QtGui4.dll.  In embedding
 * mode Qt never moves or shows the native HWNDs, so window position and
 * visibility have to come from Qt itself.  MSVC member functions use
 * thiscall; GCC supports that on i386. */
typedef void *(__cdecl    *PFN_QWidget_find)(HWND);
typedef int   (__thiscall *PFN_QWidget_int)(void *self);
typedef unsigned char (__thiscall *PFN_QWidget_bool)(void *self);
static PFN_QWidget_find  qwFind;
static PFN_QWidget_int   qwX, qwY, qwWidth, qwHeight;
static PFN_QWidget_bool  qwIsVisible;
typedef void (__thiscall *PFN_QWidget_move)(void *self, int x, int y);
static PFN_QWidget_move  qwMove;
typedef void *(__cdecl *PFN_QApp_widget)(void);
static PFN_QApp_widget   qaActivePopup;
static PFN_QWidget_int   qwWindowType;
typedef HWND (__thiscall *PFN_QWidget_winId)(void *self);
static PFN_QWidget_winId qwWinId;


/* ------------------------------------------------------------------------ */
/* Host callbacks (stdcall).  For now they only log, so we can learn what    */
/* the game asks for.                                                        */
/* ------------------------------------------------------------------------ */
static void __stdcall cbSlot0(const char *s)
{ LOG("cb Slot0(\"%s\")", s ? s : "(null)"); }
static void __stdcall cbSlot1(const char *a, const char *b)
{ LOG("cb Slot1(\"%s\", \"%s\")", a ? a : "(null)", b ? b : "(null)"); }
static void __stdcall cbLoadSound(const void *d, int n, int f)
{ (void)d; LOG("cb LoadSound(%p, %d bytes, %d)", d, n, f); }
static void __stdcall cbLoadMusic(const void *d, int n, int f)
{ (void)d; LOG("cb LoadMusic(%p, %d bytes, %d)", d, n, f); }
static void __stdcall cbSetSoundVolume(float v) { LOG("cb SetSoundVolume(%f)", v); }
static void __stdcall cbSetMusicVolume(float v) { LOG("cb SetMusicVolume(%f)", v); }
static void __stdcall cbStopAudio(void) { LOG("cb StopAudio()"); }
static void __stdcall cbSlot7(void) { LOG("cb Slot7() -- unexpected; arg count unknown"); }

static const LonHostCallbacks g_callbacks = {
    cbSlot0, cbSlot1, cbLoadSound, cbLoadMusic,
    cbSetSoundVolume, cbSetMusicVolume, cbStopAudio, cbSlot7,
};

/* ------------------------------------------------------------------------ */
/* Window bookkeeping                                                        */
/* ------------------------------------------------------------------------ */
#define MAX_QT_WINDOWS 256
#define HOST_STYLE (WS_OVERLAPPEDWINDOW & ~(WS_THICKFRAME | WS_MAXIMIZEBOX))

typedef struct {
    HWND hwnd;
    int x, y, w, h;       /* in host client coordinates */
    const unsigned char *bits;
    int stride;
    int valid;
} QtWin;

static HWND  g_host;
static QtWin g_wins[MAX_QT_WINDOWS];
static int   g_nwins;

static HDC     g_backDC;
static HBITMAP g_backBmp;
static unsigned char *g_backBits;
static int g_backW, g_backH;

static HWND g_mouseGrab;   /* Qt window that got the button press */
static int  g_buttons;     /* currently held Qt buttons */
static HWND g_focusWin;    /* Qt window we last told it has focus */

/* Logs what GetWindowSurfaceData returns the first time we see each
 * window, so the meaning of its three ints can be checked. */
static HWND g_seen[MAX_QT_WINDOWS];
static int  g_nseen;

static int seen_before(HWND h)
{
    int i;
    for (i = 0; i < g_nseen; i++) if (g_seen[i] == h) return 1;
    if (g_nseen < MAX_QT_WINDOWS) g_seen[g_nseen++] = h;
    return 0;
}

/* ---- Widget-tree dump (F12): for finding UI controls while reversing ----
 * Writes every visible widget of every Qt top-level window to the log:
 * depth, class, objectName, screen rectangle (= lon.sh game coordinates).
 * Qt 4 member functions returning a class use MSVC's hidden return pointer,
 * which comes first on the stack after `this`. */
typedef void *(__thiscall *PFN_QObject_children)(void *self);           /* -> QList<QObject*>* */
typedef void *(__thiscall *PFN_QObject_objectName)(void *self, void **ret);
typedef void *(__thiscall *PFN_QString_toLatin1)(void **self, void **ret);
typedef const char *(__thiscall *PFN_QByteArray_constData)(void **self);
typedef void *(__thiscall *PFN_QWidget_mapToGlobal)(void *self, int *ret, const int *pt);
static PFN_QObject_children     qoChildren;
static PFN_QObject_objectName   qoObjectName;
static PFN_QString_toLatin1     qsToLatin1;
static PFN_QByteArray_constData qbConstData;
static PFN_QWidget_mapToGlobal  qwMapToGlobal;
static const void *g_qwidgetMeta;   /* &QWidget::staticMetaObject */

/* QMetaObject layout: { superdata, stringdata (class name first), ... } */
static const void *meta_of(void *obj)
{
    typedef const void *(__thiscall *PFN_meta)(void *);
    return ((PFN_meta)(*(void ***)obj)[0])(obj);
}
static const char *meta_class(const void *mo) { return ((const char *const *)mo)[1]; }
static int is_widget(void *obj)
{
    const void *mo;
    for (mo = meta_of(obj); mo; mo = *(const void *const *)mo)
        if (mo == g_qwidgetMeta) return 1;
    return 0;
}
static const char *object_name(void *obj)
{
    void *qs = NULL, *ba = NULL;          /* leaked: debug-only */
    qoObjectName(obj, &qs);
    qsToLatin1(&qs, &ba);
    return qbConstData(&ba);
}

/* Graphics-scene items (the game board/HUD live in a QGraphicsView). */
typedef void *(__thiscall *PFN_QGView_scene)(void *self);
typedef void *(__thiscall *PFN_QGScene_items)(void *self, void **ret);
typedef unsigned char (__thiscall *PFN_QGItem_bool)(void *self);
typedef void *(__thiscall *PFN_QGItem_rect)(void *self, double *ret);
typedef double (__thiscall *PFN_QGItem_double)(void *self);
typedef void *(__thiscall *PFN_QGItem_flags)(void *self, int *ret);
typedef void *(__thiscall *PFN_QGItem_string)(void *self, void **ret);
static PFN_QGView_scene  qgvScene;
static PFN_QGScene_items qgsItems;
static PFN_QGItem_bool   qgiIsVisible, qgiIsEnabled;
static PFN_QGItem_rect   qgiSceneRect;
static PFN_QGItem_double qgiZValue;
static PFN_QGItem_flags  qgiButtons;
static PFN_QGItem_string qgiToolTip;
static void *g_dumpedScenes[16];
static int g_ndumpedScenes;

/* MSVC RTTI: vtable[-1] = complete object locator; +12 = type descriptor,
 * whose name (".?AVClass@@") starts at +8. */
static const char *rtti_name(void *obj)
{
    const char *const *col = ((const char *const **)(*(void ***)obj))[-1];
    const char *td = col[3];
    return td ? td + 8 : "?";
}

static int meta_inherits(void *obj, const char *cls)
{
    const void *mo;
    for (mo = meta_of(obj); mo; mo = *(const void *const *)mo)
        if (strcmp(meta_class(mo), cls) == 0) return 1;
    return 0;
}

static void dump_scene(void *view, int depth)
{
    void *scene, *items = NULL, *tip = NULL, *ba = NULL;
    const int *list;
    int i, k;
    if (!qgvScene || !(scene = qgvScene(view))) return;
    for (k = 0; k < g_ndumpedScenes; k++) if (g_dumpedScenes[k] == scene) return;
    if (g_ndumpedScenes < 16) g_dumpedScenes[g_ndumpedScenes++] = scene;
    qgsItems(scene, &items);
    list = (const int *)items;
    LOG("%*s[scene %p: %d items; rect=scene coords, btn=accepted mouse buttons]",
        depth * 2, "", scene, list[3] - list[2]);
    for (i = list[2]; i < list[3]; i++) {
        void *it = ((void **)(list + 5))[i];
        double r[4];
        int btn = 0;
        const char *t;
        if (!it || !qgiIsVisible(it)) continue;
        qgiSceneRect(it, r);
        qgiButtons(it, &btn);
        tip = NULL; ba = NULL;
        qgiToolTip(it, &tip);
        qsToLatin1(&tip, &ba);
        t = qbConstData(&ba);
        LOG("%*s%s (%.0f,%.0f %.0fx%.0f) z=%.1f en=%d btn=%d%s%s", depth * 2 + 2, "",
            rtti_name(it), r[0], r[1], r[2], r[3], qgiZValue(it),
            qgiIsEnabled(it), btn, *t ? " tip=" : "", t);
    }
}

static void dump_widget(void *w, int depth)
{
    int pt[2] = { 0, 0 }, g[2] = { 0, 0 };
    const int *list;
    int i;
    if (!qwIsVisible(w) || depth > 40) return;
    qwMapToGlobal(w, g, pt);
    LOG("%*s%s \"%s\" (%d,%d %dx%d)", depth * 2, "", meta_class(meta_of(w)),
        object_name(w), g[0], g[1], qwWidth(w), qwHeight(w));
    /* QListData::Data: ref, alloc, begin, end, sharable, array[] */
    if (meta_inherits(w, "QGraphicsView")) dump_scene(w, depth + 1);
    list = *(const int **)qoChildren(w);
    for (i = list[2]; i < list[3]; i++) {
        void *c = ((void **)(list + 5))[i];
        if (c && is_widget(c)) dump_widget(c, depth + 1);
    }
}

static void dump_widget_tree(void)
{
    HWND list[MAX_QT_WINDOWS];
    int n, i;
    if (!qoChildren) { LOG("widget dump unavailable"); return; }
    n = pGetWindows(list, MAX_QT_WINDOWS);
    if (n > MAX_QT_WINDOWS) n = MAX_QT_WINDOWS;
    g_ndumpedScenes = 0;
    LOG("---- widget tree (%d top-level windows) ----", n);
    for (i = 0; i < n; i++) {
        void *w = qwFind(list[i]);
        if (w) dump_widget(w, 0);
    }
    LOG("---- end widget tree ----");
    fflush(g_log);
}

/* The game's main window: pinned to (0,0) with the host sized to fit.
 * (Left alone, the game centres it on a desktop larger than our window.) */
static HWND g_mainWin;
static int  g_mainW, g_mainH;
static DWORD g_mainTick;   /* GetTickCount when the main window appeared */

static void set_host_client_size(int cw, int ch)
{
    RECT r = { 0, 0, cw, ch };
    DWORD style = (DWORD)GetWindowLongW(g_host, GWL_STYLE);
    AdjustWindowRect(&r, style, FALSE);
    SetWindowPos(g_host, NULL, 0, 0, r.right - r.left, r.bottom - r.top,
                 SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE);
}

static void track_main_window(HWND h, void *widget, int qw, int qh)
{
    if (!g_mainWin) {
        if (qw < 640 || qh < 480) return;
        g_mainWin = h;
        g_mainTick = GetTickCount();
        LOG("main window %p (%dx%d)", (void *)h, qw, qh);
    } else if (h != g_mainWin) {
        return;
    }
    if (qwX(widget) != 0 || qwY(widget) != 0) qwMove(widget, 0, 0);
    if (qw != g_mainW || qh != g_mainH) {
        g_mainW = qw; g_mainH = qh;
        set_host_client_size(qw, qh);
    }
}

/* Collect visible Qt top-level windows with their surfaces, bottom first. */
/* Dirty area for render() (session 43): rendering every frame (clear 3 MB,
 * composite every window pixel by pixel, BitBlt the whole frame through
 * winex11, ~66 fps) kept an idle client at ~40-55% CPU.  Qt tells us what
 * changed: GetWindowRepaintRects (window-local rects; must be read before
 * GetWindowSurfaceData, which clears them), and a change in the window list
 * or geometry repaints everything.  refresh_windows() is also used for hit
 * tests, so the dirty area is collected here and consumed by render().
 * LON_FULL_RENDER=1: old behaviour (redraw everything each frame). */
static RECT g_dirty;            /* host coords; empty when right <= left */
static int  g_full_render = -1;
static QtWin g_prev_wins[MAX_QT_WINDOWS];
static int   g_prev_nwins;

static void dirty_add(int l, int t, int r, int b)
{
    if (r <= l || b <= t) return;
    if (g_dirty.right <= g_dirty.left) { g_dirty.left = l; g_dirty.top = t; g_dirty.right = r; g_dirty.bottom = b; return; }
    if (l < g_dirty.left) g_dirty.left = l;
    if (t < g_dirty.top) g_dirty.top = t;
    if (r > g_dirty.right) g_dirty.right = r;
    if (b > g_dirty.bottom) g_dirty.bottom = b;
}

static void dirty_all(void) { dirty_add(-100000, -100000, 100000, 100000); }

static void refresh_windows(void)
{
    HWND list[MAX_QT_WINDOWS];
    int n, i;

    n = pGetWindows(list, MAX_QT_WINDOWS);
    if (n > MAX_QT_WINDOWS) n = MAX_QT_WINDOWS;
    g_nwins = 0;

    for (i = 0; i < n; i++) {
        QtWin *w = &g_wins[g_nwins];
        void *widget, *bits = NULL;
        int a = 0, b = 0, c = 0, qw, qh;

        widget = qwFind(list[i]);
        if (!widget || !qwIsVisible(widget)) continue;

        {
            /* before GetWindowSurfaceData, which clears them */
            RECT rr[64];
            int nr = pGetWindowRepaintRects ? pGetWindowRepaintRects(list[i], rr, 64) : -1;
            int wx = qwX(widget), wy = qwY(widget);
            if (nr < 0 || nr > 64) dirty_add(wx, wy, wx + qwWidth(widget), wy + qwHeight(widget));
            else for (int k = 0; k < nr; k++)
                dirty_add(wx + rr[k].left, wy + rr[k].top, wx + rr[k].right, wy + rr[k].bottom);
        }
        if (!pGetWindowSurfaceData(list[i], &bits, &a, &b, &c) || !bits)
            continue;

        qw = qwWidth(widget);
        qh = qwHeight(widget);
        track_main_window(list[i], widget, qw, qh);

        if (!seen_before(list[i]))
            LOG("window %p: type 0x%x qt pos (%d,%d) size %dx%d; surface bits=%p a=%d b=%d c=%d",
                (void *)list[i], qwWindowType(widget), qwX(widget), qwY(widget),
                qw, qh, bits, a, b, c);

        w->hwnd = list[i];
        w->x = qwX(widget);
        w->y = qwY(widget);
        w->bits = bits;
        /* Expected: a=width, b=height, c=bytes per line.  Clamp to what
         * the widget reports so a wrong guess can't read out of bounds. */
        w->w = a < qw ? a : qw;
        w->h = b < qh ? b : qh;
        w->stride = c;
        w->valid = (c >= w->w * 4 && w->w > 0 && w->h > 0);
        if (!w->valid) continue;
        g_nwins++;
    }
    /* a window appeared, closed, moved, resized or got a new surface */
    if (g_nwins != g_prev_nwins) dirty_all();
    else for (i = 0; i < g_nwins; i++) {
        const QtWin *a = &g_wins[i], *b = &g_prev_wins[i];
        if (a->hwnd != b->hwnd || a->x != b->x || a->y != b->y || a->w != b->w ||
            a->h != b->h || a->bits != b->bits || a->stride != b->stride) { dirty_all(); break; }
    }
    memcpy(g_prev_wins, g_wins, sizeof(QtWin) * g_nwins);
    g_prev_nwins = g_nwins;
}

static void ensure_backbuffer(int cw, int ch)
{
    BITMAPINFO bi;
    if (cw == g_backW && ch == g_backH && g_backDC) return;
    if (g_backBmp) DeleteObject(g_backBmp);
    if (!g_backDC) g_backDC = CreateCompatibleDC(NULL);
    memset(&bi, 0, sizeof bi);
    bi.bmiHeader.biSize = sizeof bi.bmiHeader;
    bi.bmiHeader.biWidth = cw;
    bi.bmiHeader.biHeight = -ch;           /* top-down */
    bi.bmiHeader.biPlanes = 1;
    bi.bmiHeader.biBitCount = 32;
    bi.bmiHeader.biCompression = BI_RGB;
    g_backBmp = CreateDIBSection(NULL, &bi, DIB_RGB_COLORS, (void **)&g_backBits, NULL, 0);
    SelectObject(g_backDC, g_backBmp);
    g_backW = cw; g_backH = ch;
}

/* Source is assumed to be premultiplied ARGB32 (Qt's raster default). */
static void composite(const QtWin *w, const RECT *clip)
{
    int y, x;
    int x0 = w->x < 0 ? -w->x : 0, y0 = w->y < 0 ? -w->y : 0;
    int x1 = w->w, y1 = w->h;
    if (w->x + x1 > g_backW) x1 = g_backW - w->x;
    if (w->y + y1 > g_backH) y1 = g_backH - w->y;
    if (clip->left - w->x > x0) x0 = clip->left - w->x;
    if (clip->top - w->y > y0) y0 = clip->top - w->y;
    if (clip->right - w->x < x1) x1 = clip->right - w->x;
    if (clip->bottom - w->y < y1) y1 = clip->bottom - w->y;

    for (y = y0; y < y1; y++) {
        const unsigned int *s = (const unsigned int *)(w->bits + y * w->stride);
        unsigned int *d = (unsigned int *)(g_backBits + (w->y + y) * g_backW * 4) + w->x;
        for (x = x0; x < x1; x++) {
            unsigned int sp = s[x], a = sp >> 24;
            if (a == 255) d[x] = sp;
            else if (a) {
                unsigned int dp = d[x], ia = 255 - a;
                unsigned int rb = ((dp & 0x00ff00ff) * ia >> 8) & 0x00ff00ff;
                unsigned int g  = ((dp & 0x0000ff00) * ia >> 8) & 0x0000ff00;
                d[x] = sp + rb + g;
            }
        }
    }
}

static void render(void)
{
    RECT rc;
    HDC dc;
    int i;

    RECT d;
    int y;

    if (g_full_render < 0) g_full_render = getenv("LON_FULL_RENDER") != NULL;
    GetClientRect(g_host, &rc);
    if (rc.right <= 0 || rc.bottom <= 0) return;
    if (rc.right != g_backW || rc.bottom != g_backH) dirty_all();
    ensure_backbuffer(rc.right, rc.bottom);

    refresh_windows();
    if (g_full_render) dirty_all();
    d = g_dirty;
    g_dirty.left = g_dirty.top = g_dirty.right = g_dirty.bottom = 0;
    if (d.left < 0) d.left = 0;
    if (d.top < 0) d.top = 0;
    if (d.right > g_backW) d.right = g_backW;
    if (d.bottom > g_backH) d.bottom = g_backH;
    {
        static unsigned frames, drawn; static unsigned long long px;
        static int stats = -1;
        if (stats < 0) stats = getenv("LON_RENDER_STATS") != NULL;
        frames++;
        if (d.right > d.left && d.bottom > d.top) { drawn++; px += (unsigned long long)(d.right - d.left) * (d.bottom - d.top); }
        if (stats && frames % 600 == 0) {
            LOG("render: %u of the last 600 frames drawn, avg %llu px", drawn, drawn ? px / drawn : 0);
            drawn = 0; px = 0;
        }
    }
    if (d.right <= d.left || d.bottom <= d.top) return;      /* nothing changed */

    for (y = d.top; y < d.bottom; y++)
        memset(g_backBits + ((size_t)y * g_backW + d.left) * 4, 0, (size_t)(d.right - d.left) * 4);
    for (i = 0; i < g_nwins; i++) composite(&g_wins[i], &d);

    dc = GetDC(g_host);
    BitBlt(dc, d.left, d.top, d.right - d.left, d.bottom - d.top, g_backDC, d.left, d.top, SRCCOPY);
    ReleaseDC(g_host, dc);
}

/* Topmost window under (x, y) that has a non-transparent pixel there.
 * Assumes later entries in GetWindows' list are on top. */
static const QtWin *hit_test(int x, int y)
{
    int i;
    for (i = g_nwins - 1; i >= 0; i--) {
        const QtWin *w = &g_wins[i];
        if (x >= w->x && y >= w->y && x < w->x + w->w && y < w->y + w->h) {
            unsigned int px = ((const unsigned int *)(w->bits + (y - w->y) * w->stride))[x - w->x];
            if (px >> 24) return w;
        }
    }
    return NULL;
}

static const QtWin *find_win(HWND h)
{
    int i;
    for (i = 0; i < g_nwins; i++) if (g_wins[i].hwnd == h) return &g_wins[i];
    return NULL;
}

/* ------------------------------------------------------------------------ */
/* Input translation                                                         */
/* ------------------------------------------------------------------------ */
static int qt_modifiers(void)
{
    int m = 0;
    if (GetKeyState(VK_SHIFT) & 0x8000)   m |= QT_ShiftModifier;
    if (GetKeyState(VK_CONTROL) & 0x8000) m |= QT_ControlModifier;
    if (GetKeyState(VK_MENU) & 0x8000)    m |= QT_AltModifier;
    return m;
}

static void set_focus_win(HWND h)
{
    if (h == g_focusWin) return;
    if (g_focusWin) pOnFocus(g_focusWin, 0);
    g_focusWin = h;
    if (h) pOnFocus(h, 1);
}

static void host_mouse_event(int type, int button, int x, int y)
{
    const QtWin *w = NULL;
    int toPopup = 0, outside = 0;

    /* Window surfaces can be freed whenever the game closes a window
     * (e.g. a menu during the previous event), so never hit-test against
     * last frame's pointers: re-query first. */
    refresh_windows();

    if (type == QT_MousePress || type == QT_MouseDblClick) g_buttons |= button;

    /* While a Qt popup (menu, flyout) is open, clicks go to it: a press
     * outside its rect is what closes it.  Plain moves still go to the
     * window under the cursor, or the window beneath the popup (e.g. the
     * sidebar that opened it) would think the mouse left and start
     * retracting. */
    if (type != QT_MouseMove || g_buttons) {
        void *popup = qaActivePopup();
        if (popup) w = find_win(qwWinId(popup));
        if (w) {
            toPopup = 1;
            outside = x < w->x || y < w->y || x >= w->x + w->w || y >= w->y + w->h;
        }
    }

    /* Like Qt on Windows: a press outside a popup closes it and is then
     * replayed to whatever is underneath, so one click switches menus. */
    if (toPopup && outside && type == QT_MousePress) {
        HWND popupHwnd = w->hwnd;
        pOnMouseEvent(popupHwnd, type, x - w->x, y - w->y, x, y,
                      button, g_buttons, qt_modifiers());
        if (qaActivePopup()) { g_mouseGrab = popupHwnd; return; }  /* still open */
        refresh_windows();
        w = hit_test(x, y);
        if (!w) { g_mouseGrab = NULL; return; }
        /* The popup had all the mouse moves, so the window underneath
         * thinks the cursor left.  Re-enter it with a move first, as a
         * real mouse would, so hover-dependent widgets accept the press. */
        pOnMouseEvent(w->hwnd, QT_MouseMove, x - w->x, y - w->y, x, y,
                      0, g_buttons & ~button, qt_modifiers());
    }

    /* While a button is held, keep sending to the window that got the
     * press (the DLL drops the grab if we switch windows mid-drag). */
    if (!w && g_mouseGrab) w = find_win(g_mouseGrab);
    if (!w) w = hit_test(x, y);

    if (w) {
        if (type == QT_MousePress) {
            g_mouseGrab = w->hwnd;
            set_focus_win(w->hwnd);
        }
        if (type != QT_MouseMove)
            LOG("mouse type %d btn %d at (%d,%d) -> %p local (%d,%d)",
                type, button, x, y, (void *)w->hwnd, x - w->x, y - w->y);
        pOnMouseEvent(w->hwnd, type, x - w->x, y - w->y, x, y,
                      button, g_buttons, qt_modifiers());
    }

    if (type == QT_MouseRelease) {
        g_buttons &= ~button;
        if (!g_buttons) g_mouseGrab = NULL;
    }
}

/* Non-character keys -> Qt::Key.  Printable keys go through WM_CHAR. */
static int qt_key_from_vk(WPARAM vk)
{
    switch (vk) {
    case VK_ESCAPE: return 0x01000000;
    case VK_TAB:    return 0x01000001;
    case VK_BACK:   return 0x01000003;
    case VK_RETURN: return 0x01000004;
    case VK_INSERT: return 0x01000006;
    case VK_DELETE: return 0x01000007;
    case VK_PAUSE:  return 0x01000008;
    case VK_HOME:   return 0x01000010;
    case VK_END:    return 0x01000011;
    case VK_LEFT:   return 0x01000012;
    case VK_UP:     return 0x01000013;
    case VK_RIGHT:  return 0x01000014;
    case VK_DOWN:   return 0x01000015;
    case VK_PRIOR:  return 0x01000016;
    case VK_NEXT:   return 0x01000017;
    case VK_SHIFT:  return 0x01000020;
    case VK_CONTROL:return 0x01000021;
    case VK_MENU:   return 0x01000023;
    }
    if (vk >= VK_F1 && vk <= VK_F24) return 0x01000030 + (int)(vk - VK_F1);
    /* Ctrl+letter / Ctrl+digit shortcuts (WM_CHAR would give control codes). */
    if ((GetKeyState(VK_CONTROL) & 0x8000) &&
        ((vk >= 'A' && vk <= 'Z') || (vk >= '0' && vk <= '9')))
        return (int)vk;
    return 0;
}

static void key_event(int type, int key, WPARAM vk, LPARAM lp)
{
    pOnKeyEvent(type, key, qt_modifiers(), (unsigned)((lp >> 16) & 0x1ff),
                (unsigned)vk, 0);
}

static int g_ready;   /* set once Initialize() has returned */

static HMODULE g_gameMod;
static void cheat_opponent_concedes(void);

static LRESULT CALLBACK host_proc(HWND h, UINT msg, WPARAM wp, LPARAM lp)
{
    int x = GET_X_LPARAM(lp), y = GET_Y_LPARAM(lp);

    if (!g_ready && msg != WM_DESTROY) return DefWindowProcW(h, msg, wp, lp);

    switch (msg) {
    case WM_MOUSEMOVE:     host_mouse_event(QT_MouseMove, 0, x, y); return 0;
    case WM_LBUTTONDOWN:   SetCapture(h); host_mouse_event(QT_MousePress, QT_LeftButton, x, y); return 0;
    case WM_LBUTTONUP:     host_mouse_event(QT_MouseRelease, QT_LeftButton, x, y); if (!g_buttons) ReleaseCapture(); return 0;
    case WM_LBUTTONDBLCLK: host_mouse_event(QT_MouseDblClick, QT_LeftButton, x, y); return 0;
    case WM_RBUTTONDOWN:   SetCapture(h); host_mouse_event(QT_MousePress, QT_RightButton, x, y); return 0;
    case WM_RBUTTONUP:     host_mouse_event(QT_MouseRelease, QT_RightButton, x, y); if (!g_buttons) ReleaseCapture(); return 0;
    case WM_RBUTTONDBLCLK: host_mouse_event(QT_MouseDblClick, QT_RightButton, x, y); return 0;
    case WM_MBUTTONDOWN:   SetCapture(h); host_mouse_event(QT_MousePress, QT_MidButton, x, y); return 0;
    case WM_MBUTTONUP:     host_mouse_event(QT_MouseRelease, QT_MidButton, x, y); if (!g_buttons) ReleaseCapture(); return 0;

    case WM_MOUSEWHEEL: {
        POINT p = { x, y };
        const QtWin *w;
        ScreenToClient(h, &p);
        refresh_windows();
        w = hit_test(p.x, p.y);
        if (w) pOnMouseWheelEvent(w->hwnd, p.x - w->x, p.y - w->y, p.x, p.y,
                                  GET_WHEEL_DELTA_WPARAM(wp), g_buttons, qt_modifiers());
        return 0;
    }

    case WM_KEYDOWN: case WM_SYSKEYDOWN:
    case WM_KEYUP:   case WM_SYSKEYUP: {
        int key = qt_key_from_vk(wp);
        int down = (msg == WM_KEYDOWN || msg == WM_SYSKEYDOWN);
        if (wp == VK_F12) {               /* host debug key: dump widgets */
            if (down) dump_widget_tree();
            return 0;
        }
        if (wp == VK_F11) {               /* host debug key: opponent concedes */
            if (down) cheat_opponent_concedes();
            return 0;
        }
        if (key) key_event(down ? QT_KeyPress : QT_KeyRelease, key, wp, lp);
        if (msg == WM_SYSKEYDOWN && wp == VK_F4) break;   /* keep Alt+F4 */
        return 0;
    }

    case WM_CHAR: {
        /* Printable characters only; control codes were sent as keys. */
        if (wp >= 0x20 && wp != 0x7f && !(GetKeyState(VK_CONTROL) & 0x8000)) {
            key_event(QT_KeyPress, (int)wp, 0, lp);
            key_event(QT_KeyRelease, (int)wp, 0, lp);
        }
        return 0;
    }

    case WM_SETCURSOR:
        if (LOWORD(lp) == HTCLIENT && pGetCurrentCursor) {
            HCURSOR c = pGetCurrentCursor();
            SetCursor(c ? c : LoadCursor(NULL, IDC_ARROW));
            return TRUE;
        }
        break;

    case WM_ACTIVATE:
        if (LOWORD(wp) == WA_INACTIVE) set_focus_win(NULL);
        break;

    case WM_ERASEBKGND:
        return 1;

    case WM_PAINT: {
        PAINTSTRUCT ps;
        BeginPaint(h, &ps);
        if (g_backDC) BitBlt(ps.hdc, 0, 0, g_backW, g_backH, g_backDC, 0, 0, SRCCOPY);
        EndPaint(h, &ps);
        return 0;
    }

    case WM_DESTROY:
        PostQuitMessage(0);
        return 0;
    }
    return DefWindowProcW(h, msg, wp, lp);
}

/* ------------------------------------------------------------------------ */
/* Startup                                                                   */
/* ------------------------------------------------------------------------ */
static int fail(const char *what)
{
    char buf[512];
    snprintf(buf, sizeof buf, "%s\n\n(GetLastError = %lu)", what, GetLastError());
    LOG("FATAL: %s", buf);
    MessageBoxA(NULL, buf, "LoN Host", MB_ICONERROR);
    return 1;
}

/* The DLL's internal assert, wa_assert(expr, file, line) (cdecl), always
 * throws, which takes down the whole game.  Redirect it here so failed
 * checks are logged and execution continues, like a release build. */
#define WA_ASSERT_RVA 0x97ba0
static const unsigned char WA_ASSERT_PROLOGUE[] = { 0x6a, 0xff, 0x68, 0xf6, 0xdf, 0x58, 0x10 };

static void __cdecl hook_wa_assert(const char *expr, const char *file, int line)
{
    LOG("wa_assert: %s  (%s:%d)", expr ? expr : "?", file ? file : "?", line);
}

/* The DLL's printf-style fatal error, wa_fatal(fmt, ...) (cdecl), which
 * also throws.  Log the message and continue as well. */
#define WA_FATAL_RVA 0x97ff0
static const unsigned char WA_FATAL_PROLOGUE[] = { 0x6a, 0xff, 0x68, 0x24, 0xe1, 0x58, 0x10 };

static void __cdecl hook_wa_fatal(const char *fmt, ...)
{
    char buf[1024];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf, sizeof buf, fmt ? fmt : "?", ap);
    va_end(ap);
    LOG("wa_fatal: %s", buf);
}

/* Overwrite a function's first bytes with a jmp to our replacement, but
 * only if they match the build we analysed (this also implies the DLL
 * loaded at its preferred base, since the prologues embed addresses). */
static void patch_jmp(HMODULE game, DWORD rva, const unsigned char *expect,
                      size_t n, void *target, const char *name)
{
    unsigned char *p = (unsigned char *)game + rva;
    DWORD old;
    if (memcmp(p, expect, n) != 0) {
        LOG("%s prologue mismatch; not patching", name);
        return;
    }
    VirtualProtect(p, 5, PAGE_EXECUTE_READWRITE, &old);
    p[0] = 0xe9;  /* jmp rel32 */
    *(LONG *)(p + 1) = (LONG)((unsigned char *)target - (p + 5));
    VirtualProtect(p, 5, old, &old);
    FlushInstructionCache(GetCurrentProcess(), p, 5);
    LOG("%s patched to log-and-continue", name);
}

/* The game's own debug log: Game::log*(game, fmt, ...) (cdecl), one per
 * channel, normally written to "<dir><channel>_<id>_<n>.log" only when a
 * debug flag in the Game is set (wa_general at RVA 0xd0140 with ~1100
 * callers: state machine, phases, buttons; wa_action at 0xd00e0).  Send
 * every line to <hostlog>.game.log instead. */
#define GAMELOG_GENERAL_RVA 0xd0140
#define GAMELOG_ACTION_RVA  0xd00e0
static const unsigned char GAMELOG_PROLOGUE[] = { 0x8b, 0x4c, 0x24, 0x04, 0x83, 0xb9, 0x1c, 0x01, 0x00, 0x00, 0x00 };
static FILE *g_gamelog;
static char g_gamelog_path[MAX_PATH + 16];
static long g_gamelog_max;   /* LON_GAMELOG_MB: start over past this size (0 = no limit) */

static void gamelog_v(const char *chan, const char *fmt, va_list ap)
{
    if (!g_gamelog) return;
    fprintf(g_gamelog, "%lu %s: ", (unsigned long)GetTickCount(), chan);
    vfprintf(g_gamelog, fmt ? fmt : "?", ap);
    fputc('\n', g_gamelog);
    fflush(g_gamelog);
    if (g_gamelog_max && ftell(g_gamelog) > g_gamelog_max) {
        FILE *f = freopen(g_gamelog_path, "w", g_gamelog);
        g_gamelog = f;
        if (f) fprintf(f, "%lu host: game log started over (LON_GAMELOG_MB)\n", (unsigned long)GetTickCount());
    }
}

static int g_authority;   /* --authority: this client runs the server half of the rules */
/* --gameserver: a non-player instance (local player 99 in SetupGame: no seat;
 * 0 would mean "every player" to sendTo) that is
 * the server of the game from its start, like SOE's game servers: every
 * player's client stays a plain client.  Implies the authority machinery
 * (flip, target tags, EndGame report) but not its UI patches. */
static int g_gameserver;

/* Per-Game authority state.  A player client has one Game at a time (a new
 * one per game; addresses can be reused, so a slot is freed when its game is
 * over).  A game server runs several at once (see gs_new_game). */
#define MAX_GAMES 64
struct game_slot {
    void *game;
    int on;            /* this Game is the server (we flipped Game+0x139) */
    int extra;         /* created by the host for a game server (gs_new_game) */
    int id;            /* extra: its game ID */
    DWORD over_tick;   /* extra: when it was over (destroyed later) */
    int reported;      /* EndGame already sent for this game */
};
static struct game_slot g_slots[MAX_GAMES];
static struct game_slot *slot_of(void *game, int create);
static int game_local(void *game) { return *(int *)((unsigned char *)game + 0x128); }

static void *g_last_game;   /* Game* seen in the latest engine log line */

static void authority_game_lost(void *game, int player, int reason);

static void __cdecl hook_gamelog_general(void *game, const char *fmt, ...)
{
    va_list ap;
    if (game) g_last_game = game;
    if (fmt && strncmp(fmt, "GAME LOST BY PLAYER: ", 21) == 0) {
        int player, reason;
        va_start(ap, fmt);
        player = va_arg(ap, int);
        reason = va_arg(ap, int);
        va_end(ap);
        authority_game_lost(game, player, reason);
    } else if (fmt && strncmp(fmt, "GAME WON BY PLAYER ", 19) == 0) {
        /* a win without a loss first (four quests completed: CommandObject_WinGame);
         * two-player games, so the other seat lost.  ("GAME WON FROM LOSS BY
         * PLAYER" follows a loss already reported: ignored.) */
        int winner;
        va_start(ap, fmt);
        winner = va_arg(ap, int);
        va_end(ap);
        authority_game_lost(game, winner == 1 ? 2 : 1, -1);
    }
    va_start(ap, fmt);
    gamelog_v("general", fmt, ap);
    va_end(ap);
}

/* LON_CMDLOG=1: the engine's second logger (RVA 0xb7fd0, cdecl (logger,
 * fmt, ...), ~740 callers; the logger is embedded in its owner, e.g. a
 * CommandObject at +0x84) prints only when its channel is enabled, so lines
 * like "CommandObject_SetProperty::doCommand (%d, %d, %s)" never show.  Send
 * them all to the game log as channel "cmd". */
#define CMDLOG_RVA 0xb7fd0
static const unsigned char CMDLOG_PROLOGUE[] = { 0x64, 0xa1, 0x00, 0x00, 0x00, 0x00, 0x6a, 0xff };

static void __cdecl hook_cmdlog(void *logger, const char *fmt, ...)
{
    va_list ap;
    (void)logger;
    va_start(ap, fmt);
    gamelog_v("cmd", fmt, ap);
    va_end(ap);
}

static void __cdecl hook_gamelog_action(void *game, const char *fmt, ...)
{
    va_list ap;
    (void)game;
    va_start(ap, fmt);
    gamelog_v("action", fmt, ap);
    va_end(ap);
}

/* Pass-through hook: copy the first n prologue bytes (must be complete
 * instructions with no relative operands) into a trampoline that jumps back
 * to the rest of the function, then jmp from the function to `target`.
 * Returns the trampoline (call it to run the original), or NULL. */
static void *hook_through(HMODULE game, DWORD rva, const unsigned char *expect,
                          size_t n, void *target, const char *name)
{
    unsigned char *p = (unsigned char *)game + rva;
    unsigned char *t;
    DWORD old;
    if (memcmp(p, expect, n) != 0) {
        LOG("%s prologue mismatch; not hooking", name);
        return NULL;
    }
    t = VirtualAlloc(NULL, 64, MEM_COMMIT | MEM_RESERVE, PAGE_EXECUTE_READWRITE);
    if (!t) return NULL;
    memcpy(t, p, n);
    t[n] = 0xe9;
    *(LONG *)(t + n + 1) = (LONG)((p + n) - (t + n + 5));
    VirtualProtect(p, 5, PAGE_EXECUTE_READWRITE, &old);
    p[0] = 0xe9;
    *(LONG *)(p + 1) = (LONG)((unsigned char *)target - (p + 5));
    VirtualProtect(p, 5, old, &old);
    FlushInstructionCache(GetCurrentProcess(), p, 5);
    LOG("%s hooked", name);
    return t;
}

/* Game::sendTo(account, cmd) (thiscall, RVA 0xf1680): every outgoing game
 * command passes here.  Game+0x139 = server flag, +0x378 = networked.
 * A __fastcall function with a dummy edx has thiscall's layout. */
#define SENDTO_RVA 0xf1680
static const unsigned char SENDTO_PROLOGUE[] = { 0x6a, 0xff, 0x68, 0x89, 0x2a, 0x59, 0x10 };
typedef void (__fastcall *sendto_fn)(void *game, void *edx, int account, void *cmd);
static sendto_fn g_sendto_orig;

static int cmd_class_id(void *cmd)
{
    typedef int (__fastcall *getid_fn)(void *, void *);
    void **vt = cmd ? *(void ***)cmd : NULL;
    return vt ? ((getid_fn)vt[6])(cmd, NULL) : -1;
}

/* Authority mode.  A client only sends its *own* player's queue to the
 * server (the queues of other players are discarded), and its game is never
 * the server (Game+0x139), so states that need the server wait forever.
 * With --authority the host sets Game+0x139 at the start of the game (see
 * hook_sendto); from then on this client's engine
 * makes the server's decisions (draws etc.) and addresses commands to each
 * player.  We tag each such command with its real target in the GameCommand
 * int64 (cmd+0x10: low = target player ID, high = AUTHORITY_MARK) and put it
 * in the local player's queue, so the client's own network code ships it;
 * the fake server forwards it to the target (or drops it if the target is
 * this player, whose engine already did the work). */
#define AUTHORITY_MARK 0x4C4F4E

/* Game::postDisplayAction(player, action) (RVA 0xe1fd0) throws away every
 * UI display action when Game+0x139 is set (a real server has no UI).  The
 * authority is also a player, so skip that check: the `jne` at RVA 0xe205f
 * after `cmp byte [esi+0x139],0`.  Local-player filtering still applies. */
static void patch_bytes(HMODULE game, DWORD rva, const unsigned char *expect,
                        const unsigned char *repl, size_t n, const char *name)
{
    unsigned char *p = (unsigned char *)game + rva;
    DWORD old;
    if (memcmp(p, expect, n) != 0) {
        LOG("%s: bytes mismatch; not patching", name);
        return;
    }
    VirtualProtect(p, n, PAGE_EXECUTE_READWRITE, &old);
    memcpy(p, repl, n);
    VirtualProtect(p, n, old, &old);
    FlushInstructionCache(GetCurrentProcess(), p, n);
    LOG("%s patched", name);
}

static struct game_slot *slot_of(void *game, int create)
{
    struct game_slot *free_slot = NULL;
    if (!game) return NULL;
    for (int i = 0; i < MAX_GAMES; i++) {
        if (g_slots[i].game == game) return &g_slots[i];
        if (!g_slots[i].game && !free_slot) free_slot = &g_slots[i];
    }
    if (!free_slot)   /* full: reuse one we never flipped (a finished client game) */
        for (int i = 0; i < MAX_GAMES && !free_slot; i++)
            if (!g_slots[i].on && !g_slots[i].extra) free_slot = &g_slots[i];
    if (!create || !free_slot) return NULL;
    memset(free_slot, 0, sizeof *free_slot);
    free_slot->game = game;
    return free_slot;
}

/* Only player 1 flips: the fake server seats the authority first
 * (LON_AUTHORITY_SEAT), so every client can be started with --authority
 * and exactly one per game becomes the server.
 *
 * When: right after the client sends its own ReadyForStartOfGame (117),
 * the first command of a game.  EQStartOfGameState then sits in
 * kWaitForDeck, and the fake server hands the decks to this client only
 * (SelectDeckForPlayer); as the server, its engine passes them on and runs
 * the whole start of the game (starting quests, opening hands, mulligan),
 * as SOE's server did. */

static void authority_flip(struct game_slot *s, const char *why)
{
    ((unsigned char *)s->game)[0x139] = 1;
    s->on = 1;
    LOG("authority: Game %p is now the server (local player %d, %s)", s->game, game_local(s->game), why);
}

/* The game server's local player (99) is no seat, and the board screen
 * dereferences the local player's object (access violation at 0x1028a159).
 * Observers are the engine's non-seat players: GameCommand_SetPlayer's
 * execute (0x1010af60) sets the local player and, on a client with an ID
 * above 2, calls Game vtable slot 109 (0x100dc310: add an observer Player
 * object with that ID unless one exists; slot 110 creates it).  The game
 * server is already the server by then, so do the same call here. */
static void gameserver_add_observer(void *game)
{
    typedef char (__thiscall *addobs_fn)(void *game, int id);
    addobs_fn fn = (addobs_fn)(*(void ***)game)[109];
    char ok = fn(game, game_local(game));
    LOG("gameserver: observer %d added to Game %p (%d)", game_local(game), game, ok);
}

/* Observers (session 27): every game on a game server also gets observer
 * player 3 from the start, so its engine sends player 3 the public view of
 * the whole game (moves, introduced cards); the server records that stream
 * and replays it to anyone who observes later. */
#define SPECTATOR_PLAYER 3
static void gameserver_add_spectator(void *game)
{
    typedef char (__thiscall *addobs_fn)(void *game, int id);
    char ok = ((addobs_fn)(*(void ***)game)[109])(game, SPECTATOR_PLAYER);
    LOG("gameserver: spectator player %d added to Game %p (%d)", SPECTATOR_PLAYER, game, ok);
}

static void __fastcall hook_sendto(void *game, void *edx, int account, void *cmd)
{
    unsigned char *g = game;
    int tagged = 0;
    int cmd_class_id_saved = cmd_class_id(cmd);   /* cmd is gone after the send */
    struct game_slot *s = slot_of(game, 1);
    if (g[0x139] && s && s->on && cmd) {
        ((int *)cmd)[4] = account;            /* +0x10 */
        ((int *)cmd)[5] = AUTHORITY_MARK;     /* +0x14 */
        tagged = account;
        account = game_local(game);
    }
    if (!g_gameserver && !g[0x139] && *(int *)(g + 0x178) == 2) {
        /* Catch-up (reconnect replay / observing, session 28): executing a
         * replayed move of the local player makes the engine send it again
         * (PlayCardState slot 31 builds a new ButtonPressed, card plays and
         * selections are re-sent); the game server took such stale moves as
         * new ones and the game broke.  Nothing a catching-up client sends
         * is new: drop it (the command object is leaked, a few per move). */
        if (g_gamelog) {
            fprintf(g_gamelog, "%lu host: catch-up: dropped sendTo account=%d class=%d from %p\n",
                    (unsigned long)GetTickCount(), account, cmd_class_id_saved, __builtin_return_address(0));
            fflush(g_gamelog);
        }
        return;
    }
    if (g_gamelog) {
        fprintf(g_gamelog, "%lu host: sendTo account=%d class=%d server=%d net=%d tagged=%d from %p\n",
                (unsigned long)GetTickCount(), account, cmd_class_id_saved,
                g[0x139], g[0x378], tagged, __builtin_return_address(0));
        fflush(g_gamelog);
    }
    g_sendto_orig(game, edx, account, cmd);
    if (g_authority && s && !s->on && !tagged && (game_local(game) == 1 || g_gameserver)
        && cmd_class_id_saved == 117) {
        authority_flip(s, "start of game");
        if (g_gameserver) {
            gameserver_add_observer(game);
            gameserver_add_spectator(game);
        } else if (!getenv("LON_NO_AUTH_SPECTATOR")) {
            /* Observers of authority games (session 38): the authority's
             * engine serves observer player 3 too, so the server gets the
             * public view (tagged for player 3) to replay to observers. */
            gameserver_add_spectator(game);
        }
    }
}

/* Game over in a networked game is decided by every client's own engine
 * (EQGame slot 43 logs "GAME LOST BY PLAYER: %d, %d" and sets Game+0x1c4;
 * a four-quest win logs "GAME WON BY PLAYER %d" instead, reason -1 here);
 * nothing goes to the server.  The real server ran the engine itself and
 * knew.  So the authority reports it: a GameCommand_EndGame (471) built with
 * the DLL's own factory function, playerID = the losing player, its bool
 * (+0x24, read only from v3) = 1 (a client executing it then wouldn't end
 * its game; the loss reason isn't sent), queued for the local player like
 * any command it sends.  The fake
 * server takes it as the game's result and never relays it. */
#define ENDGAME_CREATE_RVA   0x104740   /* () -> GameCommand_EndGame* */
#define GAMECMD_SETGAME_RVA  0xff1f0    /* thiscall (Game*) */
#define GAMECMD_SETPLAYER_RVA 0xfee70   /* thiscall (int) */

static void authority_game_lost(void *game, int player, int reason)
{
    typedef void *(__cdecl *create_fn)(void);
    typedef void (__thiscall *set_fn)(void *cmd, void *arg);
    typedef void (__thiscall *seti_fn)(void *cmd, int arg);
    unsigned char *base = (unsigned char *)g_gameMod;
    void *cmd;
    struct game_slot *s = slot_of(game, 0);
    if (!s || !s->on || !g_sendto_orig || !base) return;
    if (s->reported) return;   /* one EndGame per game (a loss can be followed by a win line) */
    s->reported = 1;
    if (getenv("LON_NO_ENDGAME")) { LOG("authority: player %d lost (EndGame report off)", player); return; }
    cmd = ((create_fn)(base + ENDGAME_CREATE_RVA))();
    if (!cmd) return;
    ((set_fn)(base + GAMECMD_SETGAME_RVA))(cmd, game);
    ((seti_fn)(base + GAMECMD_SETPLAYER_RVA))(cmd, player);
    ((unsigned char *)cmd)[0x24] = 1;   /* bool, serialized as 0/1 */
    LOG("authority: player %d lost (reason %d): sending GameCommand_EndGame", player, reason);
    g_sendto_orig(game, NULL, game_local(game), cmd);
}

/* Observers and reconnects (session 27).  A client joining a running game
 * gets the whole game at once: GameCommand_SendSerializedGame (262): its
 * execute (0x1010a340) inflates mSerializedGame (+0x24, uncompressed length
 * +0x28, compressed length +0x2c) and has the game read itself from it
 * (EQGame's serializable part at +0x10, vtable slot 9 read / slot 10
 * write), logging "Game Reconstructed.".  Building one is server code that
 * isn't in the client DLL, so the game server's host does it: the server
 * sends the game server a GameCommand_SetObserverMode (66; GameCommand base
 * playerID = the player to serve, +0x24 bool mode, +0x28 account ID) and
 * this hook, instead of the original execute (which would also put the game
 * server's own game in observer mode, Game+0x13a, and set Game+0x178 = 2):
 *  - mode 1 (a new observer): adds that player as an observer (Game slot
 *    109; skipped for an ID that exists) and sets its account
 *    (0x100d9440 getPlayer, 0x101860d0 setAccount);
 *  - then writes the game into an engine stream (0x10097560 init; buffer
 *    +0, length +4), wraps it as a zlib stream of stored blocks (no
 *    compressor needed; the client's uncompress takes it) and sends a
 *    SendSerializedGame (factory create 0x1010a660) to that player through
 *    hook_sendto, which tags it with the target.
 * Plain clients run the original execute (observer mode on). */
#define SETOBS_EXEC_RVA     0x10abd0
static const unsigned char SETOBS_PROLOGUE[] = { 0x56, 0x8b, 0xf1, 0x83, 0x7e, 0x08, 0x00 };
#define SERGAME_CREATE_RVA  0x10a660   /* () -> GameCommand_SendSerializedGame* */
#define GETPLAYER_RVA       0x0d9440   /* Game thiscall (int id) -> Player* */
#define PLAYER_SETACCT_RVA  0x1860d0   /* Player thiscall (int account) */
#define DLL_NEW_RVA         0x58310e   /* the DLL's operator new */
#define DLL_FREE_IAT_RVA    0x5ef2ec   /* the DLL's CRT free (import slot) */
typedef char (__fastcall *setobs_fn)(void *cmd, void *edx);
static setobs_fn g_setobs_orig;

struct lon_stream { unsigned char *buf; int len, cap, pos, x; };

static unsigned long adler32_(const unsigned char *p, size_t n)
{
    unsigned long a = 1, b = 0;
    while (n) {
        size_t k = n < 5552 ? n : 5552;
        n -= k;
        while (k--) { a += *p++; b += a; }
        a %= 65521; b %= 65521;
    }
    return b << 16 | a;
}

/* zlib stream of stored deflate blocks around raw bytes; *out_len set.
 * Allocated with the DLL's operator new (the command's dtor frees it). */
static unsigned char *zlib_stored(const unsigned char *raw, int n, int *out_len)
{
    typedef void *(__cdecl *new_fn)(unsigned size);
    int blocks = n / 65535 + 1, total = 2 + blocks * 5 + n + 4, off = 0;
    unsigned char *z = ((new_fn)((unsigned char *)g_gameMod + DLL_NEW_RVA))((unsigned)total), *p = z;
    unsigned long ad = adler32_(raw, (size_t)n);
    if (!z) return NULL;
    *p++ = 0x78; *p++ = 0x01;
    for (int b = 0; b < blocks; b++) {
        int k = n - off < 65535 ? n - off : 65535;
        *p++ = (unsigned char)(b == blocks - 1);
        *p++ = (unsigned char)(k & 0xff); *p++ = (unsigned char)(k >> 8);
        *p++ = (unsigned char)(~k & 0xff); *p++ = (unsigned char)((~k >> 8) & 0xff);
        memcpy(p, raw + off, (size_t)k);
        p += k; off += k;
    }
    *p++ = (unsigned char)(ad >> 24); *p++ = (unsigned char)(ad >> 16);
    *p++ = (unsigned char)(ad >> 8);  *p++ = (unsigned char)ad;
    *out_len = (int)(p - z);
    return z;
}

static void gameserver_send_snapshot(void *game, int player)
{
    typedef char (__thiscall *ser_fn)(void *obj, struct lon_stream *s);
    typedef void *(__cdecl *create_fn)(void);
    typedef void (__thiscall *set_fn)(void *cmd, void *arg);
    typedef void (__thiscall *seti_fn)(void *cmd, int arg);
    unsigned char *base = (unsigned char *)g_gameMod;
    void *ser = (unsigned char *)game + 0x10;
    struct lon_stream st = { 0 };
    unsigned char *z;
    int zlen = 0;
    void *cmd;
    void (__cdecl *dll_free)(void *) = *(void (__cdecl **)(void *))(base + DLL_FREE_IAT_RVA);
    char ok = ((ser_fn)(*(void ***)ser)[10])(ser, &st);
    if (!ok || !st.buf) { LOG("gameserver: serializing game %p failed", game); if (st.buf) dll_free(st.buf); return; }
    z = zlib_stored(st.buf, st.len, &zlen);
    cmd = z ? ((create_fn)(base + SERGAME_CREATE_RVA))() : NULL;
    if (!cmd) { dll_free(st.buf); return; }
    ((set_fn)(base + GAMECMD_SETGAME_RVA))(cmd, game);
    ((seti_fn)(base + GAMECMD_SETPLAYER_RVA))(cmd, player);
    *(unsigned char **)((unsigned char *)cmd + 0x24) = z;
    *(int *)((unsigned char *)cmd + 0x28) = st.len;
    *(int *)((unsigned char *)cmd + 0x2c) = zlen;
    LOG("gameserver: game %p (id %d) serialized, %d bytes: SendSerializedGame to player %d",
        game, *(int *)((unsigned char *)game + 0x14), st.len, player);
    dll_free(st.buf);   /* the engine stream grows with the DLL CRT's realloc */
    hook_sendto(game, NULL, player, cmd);
}

static char __fastcall hook_setobs_exec(void *cmd, void *edx)
{
    typedef char (__thiscall *addobs_fn)(void *game, int id);
    typedef void *(__thiscall *getp_fn)(void *game, int id);
    typedef void (__thiscall *seta_fn)(void *player, int account);
    unsigned char *c = cmd, *base = (unsigned char *)g_gameMod;
    void *game = *(void **)(c + 8);
    int player = *(int *)(c + 4), mode = c[0x24], account = *(int *)(c + 0x28);
    if (!g_gameserver) {
        /* A plain client: the original turns observer mode on (+0x13a
         * observer flag, +0x178 = 2 catch-up).  For a returning player
         * (reconnect replay, session 28) the flag laid the board out as an
         * observer's (own side at the top) and kept the PASS/DONE button
         * there: for a player that already has a seat in the game, keep the
         * flag as it was.  A new observer needs it (crash at 0x1028a159). */
        typedef void *(__thiscall *getp_fn)(void *game, int id);
        int seat = game && ((getp_fn)(base + GETPLAYER_RVA))(game, player) != NULL;   /* else a new observer Player */
        char was = game ? ((char *)game)[0x13a] : 1, r = g_setobs_orig(cmd, edx);
        if (seat && !was && mode) {
            ((char *)game)[0x13a] = 0;
            LOG("replay: SetObserverMode for seat %d: catch-up only (observer flag kept off)", player);
        }
        return r;
    }
    if (!game || !((unsigned char *)game)[0x139])
        return g_setobs_orig(cmd, edx);
    LOG("gameserver: SetObserverMode player %d mode %d account %d", player, mode, account);
    if (mode) {
        void *p;
        ((addobs_fn)(*(void ***)game)[109])(game, player);
        p = ((getp_fn)(base + GETPLAYER_RVA))(game, player);
        if (p) ((seta_fn)(base + PLAYER_SETACCT_RVA))(p, account);
    }
    gameserver_send_snapshot(game, player);
    return 1;
}

/* Reconnect replay (session 28).  A returning player's client replays its
 * seat's log in catch-up mode (Game+0x178 = 2, see SetObserverMode), which
 * includes its own earlier moves.  PlayCardState::buttonPressed (vtable
 * slot 40, RVA 0x180a80, thiscall (player, button)) asks the local player
 * "Are you sure?" (message 10426) when DONE is pressed with plays left,
 * unless flag +0xf0 or +0xf1 is set; the YES runs it again with +0xf1 set
 * and only then is GameCommand_ButtonPressed sent (slot 31).  So every
 * ButtonPressed on the wire was confirmed already, but a replayed one met
 * the question again and the next replayed move failed ("cardSelected
 * returned false", the client's "error has occurred" box).  While the game
 * catches up, mark the question as answered. */
#define PCS_BUTTON_RVA 0x180a80
static const unsigned char PCS_BUTTON_PROLOGUE[] = { 0x6a, 0xff, 0x68, 0xd5, 0xda, 0x59, 0x10 };
#define STATE_GETGAME_RVA 0x1aa800   /* State thiscall () -> Game* */
typedef char (__fastcall *pcs_button_fn)(void *state, void *edx, int player, int button);
static pcs_button_fn g_pcs_button_orig;

static char __fastcall hook_pcs_button(void *state, void *edx, int player, int button)
{
    typedef unsigned char *(__thiscall *getgame_fn)(void *state);
    unsigned char *game = ((getgame_fn)((unsigned char *)g_gameMod + STATE_GETGAME_RVA))(state);
    if (game && *(int *)(game + 0x178) == 2 && !((unsigned char *)state)[0xf1]) {
        LOG("replay: ButtonPressed %d from player %d in catch-up mode: confirmed", button, player);
        ((unsigned char *)state)[0xf1] = 1;
    }
    return g_pcs_button_orig(state, edx, player, button);
}

/* Once the authority's game is over (Game+0x1c4), it has no server work
 * left: make it a plain client again.  Leaving the end screen of a game that
 * still had the server flag crashed the client (access violation in the UI
 * event dispatcher 0x103f7230, session 14).  The game-over messages
 * ("Sending 'Your opponent has surrendered...'") are done by then. */
/* The game server gets an end screen too (Victory/Defeat dialog); until it
 * leaves it, the next LaunchGame + SetupGame do nothing.  Leave it like a
 * player: OK on the dialog, then Exit (back to the lobby). */
static DWORD g_gs_over_tick;   /* 0 = no end screen to leave */

static void gs_click(int x, int y)
{
    host_mouse_event(QT_MouseMove, 0, x, y);
    host_mouse_event(QT_MousePress, QT_LeftButton, x, y);
    host_mouse_event(QT_MouseRelease, QT_LeftButton, x, y);
}

static void gameserver_leave_end_screen(void)
{
    static int step;
    DWORD dt;
    if (!g_gs_over_tick) { step = 0; return; }
    dt = GetTickCount() - g_gs_over_tick;
    if (step == 0 && dt > 3000) { LOG("gameserver: end screen OK"); gs_click(776, 575); step = 1; }
    else if (step == 1 && dt > 6000) { LOG("gameserver: end screen Exit"); gs_click(675, 580); g_gs_over_tick = 0; }
}

/* Several games in one game server (session 18).  The engine keeps every
 * Game in a map by game ID (0x1078c04c; Game::getGame(id) = 0x100df090,
 * which falls back to the client-side instance 0x1078c048 for an unknown ID
 * and, on a server, asserts the ID matches).  A client only ever creates
 * the client-side instance (EQMatchCommand_LaunchGame) and only ticks that
 * one (WAEventDispatcher::event 0x103f7230 -> Game slot 36, the per-frame
 * send/update).  So the game server gets no LaunchGame at all; when a
 * command for an unknown game ID arrives (the fake server sends SetupGame
 * first), getGame here creates a new EQGame (operator new 0x408, ctor
 * 0x10272a40: the base ctor maps it under ID 0 and only becomes the
 * client-side instance if there is none).  SetupGame's execute then sets its
 * ID (0x100e1d10, re-maps it), local player 99 and calls setup (slot 9),
 * which starts it (slot 40) and sends ReadyForStartOfGame -> hook_sendto
 * flips it.  The host ticks every such game each frame and deletes it
 * (slot 0, scalar deleting dtor) some seconds after its game is over. */
#define GETGAME_RVA     0xdf090
#define EQGAME_SIZE     0x408
#define EQGAME_CTOR_RVA 0x272a40
#define OPNEW_RVA       0x58310e
#define GS_DESTROY_MS   15000
static const unsigned char GETGAME_PROLOGUE[] = { 0x83, 0xec, 0x08, 0x83, 0x7c, 0x24, 0x0c, 0x00 };
typedef void *(__cdecl *getgame_fn)(int id);
static getgame_fn g_getgame_orig;
static int g_dead_ids[64], g_dead_n;   /* destroyed games: never recreate */

static void *gs_new_game(int id)
{
    typedef void *(__cdecl *new_fn)(unsigned size);
    typedef void *(__thiscall *ctor_fn)(void *self);
    unsigned char *base = (unsigned char *)g_gameMod;
    struct game_slot *s;
    void *mem, *game;
    int free_slots = 0;
    for (int i = 0; i < MAX_GAMES; i++) free_slots += !g_slots[i].game;
    if (!free_slots) {   /* refuse: an untracked game is never ticked and its commands go astray */
        LOG("gameserver: no free game slot for game %d (%d in use): its commands are dropped", id, MAX_GAMES);
        return NULL;
    }
    mem = ((new_fn)(base + OPNEW_RVA))(EQGAME_SIZE);
    if (!mem) return NULL;
    game = ((ctor_fn)(base + EQGAME_CTOR_RVA))(mem);
    s = slot_of(game, 1);
    if (!s) { LOG("gameserver: no free game slot for game %d", id); return game; }
    s->extra = 1;
    s->id = id;
    LOG("gameserver: new EQGame %p for game %d", game, id);
    return game;
}

/* The network receive code (0x101740e0) runs every incoming GameCommand only
 * if getGame(1) (a fixed 1) returns a game: with no game ID 1 that's the
 * client-side instance, i.e. "is there a game at all".  A game server has no
 * client-side game, so answer that call with any game it runs (the command
 * was already read, so its own game exists by then). */
#define RECV_HAVEGAME_RET_RVA 0x1742b6
/* GameCommand's read (0x100ff0a0) looks its game up right after reading the
 * ID (call returns to 0x100ff0b7) and keeps the Game* at cmd+8.  The receive
 * loop reads a command, then does the getGame(1) check above, then runs it.
 * A command for a game this game server doesn't run (finished and deleted,
 * or refused for lack of slots) must not run: the engine would fall back to
 * another game (seen: a late concede ran in a live game, assert "myPlayer"
 * eqgame.cpp:2998, access violation).  So the read's lookup is remembered
 * and the receive check answers "no game" for it: the command is deleted
 * unexecuted. */
#define CMDREAD_GETGAME_RET_RVA 0xff0b7
static int g_read_id, g_read_ok = 1;

static int gs_runs(void *game, int id)
{
    for (int i = 0; i < MAX_GAMES; i++)
        if (game && g_slots[i].game == game && g_slots[i].extra && g_slots[i].id == id) return 1;
    return 0;
}

static void *__cdecl hook_getgame_inner(int id);

static void *__cdecl hook_getgame(int id)
{
    void *res;
    void *ret = __builtin_return_address(0);
    if (g_gameserver && ret == (unsigned char *)g_gameMod + RECV_HAVEGAME_RET_RVA) {
        if (!g_read_ok) {
            LOG("gameserver: command for game %d dropped (not a game this server runs)", g_read_id);
            g_read_ok = 1;
            return NULL;
        }
        res = g_getgame_orig(id);
        for (int i = 0; i < MAX_GAMES && !res; i++)
            if (g_slots[i].game && g_slots[i].extra) res = g_slots[i].game;
        return res;
    }
    res = hook_getgame_inner(id);
    if (g_gameserver && ret == (unsigned char *)g_gameMod + CMDREAD_GETGAME_RET_RVA) {
        g_read_id = id;
        g_read_ok = gs_runs(res, id);
    }
    return res;
}

static void *__cdecl hook_getgame_inner(int id)
{
    void *res;
    if (g_gameserver && id) {
        for (int i = 0; i < MAX_GAMES; i++)   /* ours, also before SetupGame maps it */
            if (g_slots[i].game && g_slots[i].extra && g_slots[i].id == id)
                return g_slots[i].game;
    }
    res = g_getgame_orig(id);
    if (g_gameserver && id && (!res || *(int *)((unsigned char *)res + 0x14) != id)) {
        for (int i = 0; i < g_dead_n; i++)
            if (g_dead_ids[i] == id) return res;
        LOG("gameserver: getGame(%d) from %p: unknown game", id, __builtin_return_address(0));
        res = gs_new_game(id);
    }
    return res;
}

static void gameserver_frame(void)
{
    typedef void (__thiscall *tick_fn)(void *game);
    typedef void *(__thiscall *dtor_fn)(void *game, int flags);
    DWORD now = GetTickCount();
    for (int i = 0; i < MAX_GAMES; i++) {
        struct game_slot *s = &g_slots[i];
        if (!s->game || !s->extra) continue;
        if (s->over_tick && now - s->over_tick > GS_DESTROY_MS) {
            void *game = s->game;
            LOG("gameserver: deleting EQGame %p (game %d)", game, s->id);
            if (g_dead_n < (int)(sizeof g_dead_ids / sizeof g_dead_ids[0])) g_dead_ids[g_dead_n++] = s->id;
            else { memmove(g_dead_ids, g_dead_ids + 1, sizeof g_dead_ids - sizeof g_dead_ids[0]); g_dead_ids[g_dead_n - 1] = s->id; }
            memset(s, 0, sizeof *s);
            if (!getenv("LON_GS_KEEP_GAMES"))
                ((dtor_fn)(*(void ***)game)[0])(game, 1);
            continue;
        }
        ((tick_fn)(*(void ***)s->game)[36])(s->game);
    }
}

static void authority_after_frame(void)
{
    for (int i = 0; i < MAX_GAMES; i++) {
        struct game_slot *s = &g_slots[i];
        unsigned char *g = s->game;
        if (!g || !s->on || !g[0x1c4]) continue;
        g[0x139] = 0;
        s->on = 0;
        LOG("authority: Game %p is over, server flag cleared", g);
        if (s->extra) s->over_tick = GetTickCount();
        else {
            if (g_gameserver) g_gs_over_tick = GetTickCount();   /* client-side game: leave its end screen */
            memset(s, 0, sizeof *s);
        }
    }
    if (g_gameserver) gameserver_frame();
    gameserver_leave_end_screen();
}

/* F11 (host debug key): make the opponent concede, so the local player
 * wins the current game through the engine's normal end-of-game path
 * (for testing what the client reports after a win, e.g. scenario
 * progress).  Game::concedeSubGame(player) at RVA 0xf8d20 (thiscall) logs
 * "Player %d has conceded sub game %d!", sends GameCommand_ConcedeGame and
 * calls Game vtable slot 43 (player, 4).  Game+0x128 = local player ID,
 * +0x1c4 = game over; player IDs are 1..n. */
#define CONCEDE_SUBGAME_RVA 0xf8d20

static void cheat_opponent_concedes(void)
{
    unsigned char *g = g_last_game;
    typedef void (__thiscall *concede_fn)(void *game, int player);
    int local, opp;
    if (!g || !g_gameMod) { LOG("F11: no game seen yet"); return; }
    if (g[0x1c4]) { LOG("F11: game %p is already over", g); return; }
    local = *(int *)(g + 0x128);
    opp = local == 1 ? 2 : 1;
    LOG("F11: game %p, local player %d: player %d concedes", g, local, opp);
    ((concede_fn)((unsigned char *)g_gameMod + CONCEDE_SUBGAME_RVA))(g, opp);
}

/* Refused or broken moves on a server engine (game server, or the authority
 * after its flip).  When the current state refuses a move from the network
 * (Game::cardPlayed / beginCardPlayed / actionPlayed / cardSelected /
 * buttonPressed), or a move names a card that doesn't exist
 * (getOrCreateCardForID), the engine builds a GameCommand_FatalError, marks
 * it fatal (+0x60, setter 0x100ca330) on a server, and hands it to
 * Game::handleFatalError (thiscall, RVA 0xf2de0, 59 callers).  Fatal = sent
 * to every player and the game ended (Game+0x1c4): one bad move from a
 * modified or buggy client ended the game for both seats.  Not fatal = the
 * engine's own "Player %d had an error, continuing the game." and nothing
 * else.  The engine state is fine after a refusal (the move was simply not
 * done), so on a server we always take the non-fatal path: the move is
 * dropped.  A plain client never gets here with Game+0x139 set and keeps its
 * FatalError (there it means it is out of sync with its server).
 * LON_FATAL_REFUSALS=1: the old behaviour. */
#define FATALERR_RVA 0xf2de0
static const unsigned char FATALERR_PROLOGUE[] = { 0x64, 0xa1, 0x00, 0x00, 0x00, 0x00 };
typedef void (__fastcall *fatalerr_fn)(void *game, void *edx, void *err);
static fatalerr_fn g_fatalerr_orig;
static long g_refused_moves;

static void __fastcall hook_fatalerr(void *game, void *edx, void *err)
{
    unsigned char *g = game, *e = err;
    if (g && e && g[0x139] && e[0x60]) {
        e[0x60] = 0;
        LOG("engine error from player %d in game %d dropped, game goes on (no FatalError; %ld so far)",
            *(int *)(e + 0x5c), *(int *)(g + 0x60), ++g_refused_moves);
    }
    g_fatalerr_orig(game, edx, err);
}

/* LON_TRACE_DELETELATER=1 (session 43): count the game's QObject::deleteLater
 * calls (its import slot) by return address and object vtable; logs the top
 * entries every 2000 calls.  For finding who mass-deletes objects. */
#define DELETELATER_IAT_RVA 0x5ef7c0
typedef void (__attribute__((thiscall)) *deletelater_fn)(void *);
static deletelater_fn g_deletelater_orig;
#define DL_SLOTS 64
static struct { DWORD key; unsigned n; } g_dl_ret[DL_SLOTS], g_dl_vt[DL_SLOTS];
static unsigned g_dl_calls;
static void dl_count(typeof(g_dl_ret) *t, DWORD key)
{
    for (int i = 0; i < DL_SLOTS; i++) {
        if ((*t)[i].key == key) { (*t)[i].n++; return; }
        if (!(*t)[i].key) { (*t)[i].key = key; (*t)[i].n = 1; return; }
    }
}
static void dl_dump(void)
{
    char buf[1024]; int o = 0;
    o += snprintf(buf + o, sizeof buf - o, "deleteLater %u calls at %lu ms; callers:", g_dl_calls, (unsigned long)GetTickCount());
    for (int i = 0; i < DL_SLOTS && g_dl_ret[i].key && o < 600; i++)
        o += snprintf(buf + o, sizeof buf - o, " %08lx x%u", (unsigned long)g_dl_ret[i].key, g_dl_ret[i].n);
    o += snprintf(buf + o, sizeof buf - o, "; vtables:");
    for (int i = 0; i < DL_SLOTS && g_dl_vt[i].key && o < 1000; i++)
        o += snprintf(buf + o, sizeof buf - o, " %08lx x%u", (unsigned long)g_dl_vt[i].key, g_dl_vt[i].n);
    LOG("%s", buf);
}
static void __attribute__((thiscall)) hook_deletelater(void *self)
{
    dl_count(&g_dl_ret, (DWORD)__builtin_return_address(0));
    dl_count(&g_dl_vt, self ? *(DWORD *)self : 0);
    if (++g_dl_calls % 1000 == 0) dl_dump();
    g_deletelater_orig(self);
}
/* ...and WAGraphicsBinderView vtable[58] (0x10426920, the binder rebuild that
 * deleteLater()s its old cards): time, card list size before/after, and Qt's
 * connection count (QConnectionList at QtCore 0x671a2f98, senders hash size). */
#define BINDER_VTBL_RVA 0x6863fc
typedef void (__attribute__((thiscall)) *binder58_fn)(void *);
static binder58_fn g_binder58_orig;
static int qlist_size(void *list)
{
    int *d = *(int **)list;
    return d ? d[3] - d[2] : -1;
}
static int qt_connections(void)
{
    unsigned char *cl = *(unsigned char **)0x671a2f98;
    if (!cl) return -1;
    int *hd = *(int **)(cl + 4);
    return hd ? hd[3] : -1;
}
static void __attribute__((thiscall)) hook_binder58(void *self)
{
    DWORD t0 = GetTickCount();
    int before = qlist_size((char *)self + 0xe8), conn0 = qt_connections();
    unsigned dl0 = g_dl_calls;
    g_binder58_orig(self);
    LOG("binder rebuild %p from %08lx: cards %d -> %d, deleteLater +%u, connections %d -> %d, %lu ms",
        self, (unsigned long)(DWORD)__builtin_return_address(0), before, qlist_size((char *)self + 0xe8), g_dl_calls - dl0, conn0, qt_connections(),
        (unsigned long)(GetTickCount() - t0));
}
static void trace_deletelater(HMODULE game)
{
    {
        void **slot = (void **)((unsigned char *)game + BINDER_VTBL_RVA) + 58;
        DWORD old;
        g_binder58_orig = (binder58_fn)*slot;
        VirtualProtect(slot, 4, PAGE_READWRITE, &old);
        *slot = (void *)hook_binder58;
        VirtualProtect(slot, 4, old, &old);
    }
    void **slot = (void **)((unsigned char *)game + DELETELATER_IAT_RVA);
    DWORD old;
    g_deletelater_orig = (deletelater_fn)*slot;
    VirtualProtect(slot, 4, PAGE_READWRITE, &old);
    *slot = (void *)hook_deletelater;
    VirtualProtect(slot, 4, old, &old);
    LOG("deleteLater trace on");
}

static void patch_wa_assert(HMODULE game)
{
    patch_jmp(game, WA_ASSERT_RVA, WA_ASSERT_PROLOGUE, sizeof WA_ASSERT_PROLOGUE,
              (void *)hook_wa_assert, "wa_assert");
    patch_jmp(game, WA_FATAL_RVA, WA_FATAL_PROLOGUE, sizeof WA_FATAL_PROLOGUE,
              (void *)hook_wa_fatal, "wa_fatal");
    /* always: the game-over report (GAME LOST BY PLAYER -> EndGame) and
     * g_last_game come from this hook, even with LON_GAMELOG=0 */
    patch_jmp(game, GAMELOG_GENERAL_RVA, GAMELOG_PROLOGUE, sizeof GAMELOG_PROLOGUE,
              (void *)hook_gamelog_general, "game log (wa_general)");
    if (g_gamelog) {
        patch_jmp(game, GAMELOG_ACTION_RVA, GAMELOG_PROLOGUE, sizeof GAMELOG_PROLOGUE,
                  (void *)hook_gamelog_action, "game log (wa_action)");
        if (getenv("LON_CMDLOG"))
            patch_jmp(game, CMDLOG_RVA, CMDLOG_PROLOGUE, sizeof CMDLOG_PROLOGUE,
                      (void *)hook_cmdlog, "command log (LON_CMDLOG)");
    }
    /* always: the catch-up filter in hook_sendto is needed without a game log too */
    g_sendto_orig = hook_through(game, SENDTO_RVA, SENDTO_PROLOGUE, sizeof SENDTO_PROLOGUE,
                                 (void *)hook_sendto, "Game::sendTo");
    install_trace_hooks(game);
    if (g_authority && !getenv("LON_FATAL_REFUSALS"))   /* --authority / --gameserver: this engine can be the server */
        g_fatalerr_orig = hook_through(game, FATALERR_RVA, FATALERR_PROLOGUE, sizeof FATALERR_PROLOGUE,
                                       (void *)hook_fatalerr, "Game::handleFatalError");
    if (g_gameserver)
        g_getgame_orig = hook_through(game, GETGAME_RVA, GETGAME_PROLOGUE, sizeof GETGAME_PROLOGUE,
                                      (void *)hook_getgame, "Game::getGame");
    if (!g_gameserver)
        g_pcs_button_orig = hook_through(game, PCS_BUTTON_RVA, PCS_BUTTON_PROLOGUE, sizeof PCS_BUTTON_PROLOGUE,
                                         (void *)hook_pcs_button, "PlayCardState::buttonPressed");
    g_setobs_orig = hook_through(game, SETOBS_EXEC_RVA, SETOBS_PROLOGUE, sizeof SETOBS_PROLOGUE,
                                     (void *)hook_setobs_exec, "SetObserverMode::execute");
    if (!getenv("LON_IMMEDIATE_LAYOUT")) {
        /* Collection filters took minutes (session 43, perf + traces): a
         * filter change makes the proxy model emit ~650 row signals, and
         * WAGraphicsView's two model handlers (0x1043d930, 0x1043d980) run
         * updateSpriteMappings() + performLayout() for each one unless the
         * view's "deferred" flag (+0x84, setter 0x1043d840) is set.  Only one
         * screen sets it; the collection binder doesn't, so it rebuilt its
         * page 650 times, each time creating 8 card sprites wired ~20x to
         * shared objects (collection controller, signal mappers, settings),
         * ~107k connections, and Qt 4.3's per-key connection chains made
         * deleting them afterwards quadratic.  Use the deferred path for
         * every view: one QTimer::singleShot(0, handleModelChanged()) per
         * burst (`jne` -> `jmp`).  LON_IMMEDIATE_LAYOUT=1 keeps the original. */
        static const unsigned char jne[] = { 0x75, 0x1a }, jmp[] = { 0xeb, 0x1a };
        patch_bytes(game, 0x43d93a, jne, jmp, 2, "WAGraphicsView deferred model update (1)");
        patch_bytes(game, 0x43d98a, jne, jmp, 2, "WAGraphicsView deferred model update (2)");
    }
    if (g_gameserver) {
        /* The game server shows no board.  EQGameScreen slot 65 (RVA
         * 0x299130, plain ret) lays out the entries of the screen's list at
         * +0x114 and crashed on a missing object for the non-seat local
         * player (0x1028a159): make it return at once. */
        static const unsigned char push_ecx[] = { 0x51 }, ret[] = { 0xc3 };
        patch_bytes(game, 0x299130, push_ecx, ret, 1, "gameserver: EQGameScreen layout (slot 65)");
        /* ...and the per-entry layout function it calls (RVA 0x288ed0,
         * thiscall, 3 args), which slot 77 also calls directly. */
        static const unsigned char prolog[] = { 0x55, 0x8b, 0xec }, ret0c[] = { 0xc2, 0x0c, 0x00 };
        patch_bytes(game, 0x288ed0, prolog, ret0c, 3, "gameserver: EQGameScreen entry layout");
    }
    if (g_authority && !g_gameserver) {
        static const unsigned char jne[] = { 0x75, 0x23 }, nop2[] = { 0x90, 0x90 };
        patch_bytes(game, 0xe205f, jne, nop2, 2, "authority: postDisplayAction server check");
        /* The four "Sending '%s' to player %d" text functions (Game.cpp,
         * RVAs 0xe2310, 0xe24b0, 0xe2600, 0xe2760) show a text only if its
         * player is the local one (Game+0x128), but skip that check on a
         * server (Game+0x139 set, +0x304 != 1): a real server displayed
         * nothing anyway, and every client makes its own texts.  With the
         * patch above the authority would show every player's texts (the
         * opponent's "You draw ..." included), so always do the check:
         * `je` -> `jmp` past the server test. */
        static const unsigned char je9[] = { 0x74, 0x09 }, jmp9[] = { 0xeb, 0x09 };
        static const DWORD text_rvas[] = { 0xe2346, 0xe24f1, 0xe263a, 0xe2797 };
        for (size_t i = 0; i < sizeof text_rvas / sizeof text_rvas[0]; i++)
            patch_bytes(game, text_rvas[i], je9, jmp9, 2, "authority: text-to-player server check");
    }
}

/* LON_TRACE_TOURNEY=1: log the tournament timer setter (LobbyManager
 * 0x1006b560: tournamentID, round, duration, group -> +0x2c/+0x30/+0x34/+0x4c)
 * and the lobby translator's group lookups (0x10459b70: out, group, key, ...)
 * that find no group in LobbyService. */
typedef void (__fastcall *settourney_fn)(void *lm, void *edx, int tid, int round, int dur, int group);
static settourney_fn g_settourney_orig;
static void __fastcall hook_settourney(void *lm, void *edx, int tid, int round, int dur, int group)
{
    LOG("trace: setTournamentTimer tid=%d round=%d duration=%d group=%d", tid, round, dur, group);
    g_settourney_orig(lm, edx, tid, round, dur, group);
}
typedef void *(__fastcall *lobbyget_fn)(void *tr, void *edx, void *out, int group, int key, void *v, int x);
static lobbyget_fn g_lobbyget_orig;
static void *__fastcall hook_lobbyget(void *tr, void *edx, void *out, int group, int key, void *v, int x)
{
    if (key == 1) LOG("trace: lobby translator get group=%d key=%d", group, key);
    return g_lobbyget_orig(tr, edx, out, group, key, v, x);
}

/* WADropDownButton::handleActionTriggered(QAction*) (0x103f1500): stores
 * the action's data in the button's QVariant at +0x28 (Qt4 QVariant: 8-byte
 * value, then the type in the low 30 bits of the next dword). */
typedef void (__fastcall *ddtrig_fn)(void *btn, void *edx, void *action);
static ddtrig_fn g_ddtrig_orig;
static void __fastcall hook_ddtrig(void *btn, void *edx, void *action)
{
    unsigned char *v;
    g_ddtrig_orig(btn, edx, action);
    v = (unsigned char *)btn + 0x28;
    LOG("trace: dropdown value set: type=%u int=%d", *(unsigned *)(v + 8) & 0x3fffffff, *(int *)v);
}
/* LobbyCommand_Join: add an entry-fee choice (0x10145c30, thiscall, int) */
typedef void (__fastcall *joinchoice_fn)(void *join, void *edx, int choice);
static joinchoice_fn g_joinchoice_orig;
static void __fastcall hook_joinchoice(void *join, void *edx, int choice)
{
    LOG("trace: Join fee choice %d", choice);
    g_joinchoice_orig(join, edx, choice);
}

/* LON_TRACE_PROP=key[,key...]: log to the game log whenever a traced card
 * property's value changes, as seen through EQCard's integer property
 * getter (vtable slot 84, 0x1021f5d0, thiscall (key, default), ret 8).
 * The engine reads combat state (71187) etc. constantly, so a change
 * shows up at the next read.  Card element ID = Card+0x34. */
#define PROPGET_RVA 0x21f5d0
static const unsigned char PROPGET_PROLOGUE[] = { 0x55, 0x8b, 0xec, 0x83, 0xe4, 0xf8 };
typedef int (__fastcall *propget_fn)(void *card, void *edx, int key, int dflt);
static propget_fn g_propget_orig;
static int g_trace_keys[32], g_ntrace_keys;
#define PROP_SLOTS 4096
static struct { int id, key, val; } g_propseen[PROP_SLOTS];

static void gamelog_f(const char *chan, const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    gamelog_v(chan, fmt, ap);
    va_end(ap);
}

static int __fastcall hook_propget(void *card, void *edx, int key, int dflt)
{
    int v = g_propget_orig(card, edx, key, dflt), i, id, h;
    for (i = 0; i < g_ntrace_keys; i++) {
        if (g_trace_keys[i] != key) continue;
        id = *(int *)((char *)card + 0x34);
        h = (unsigned)(id * 31 + key) % PROP_SLOTS;
        while (g_propseen[h].id && !(g_propseen[h].id == id && g_propseen[h].key == key))
            h = (h + 1) % PROP_SLOTS;
        if (!g_propseen[h].id || g_propseen[h].val != v) {
            gamelog_f("prop", "card %d property %d: %d -> %d", id, key,
                      g_propseen[h].id ? g_propseen[h].val : -1, v);
            g_propseen[h].id = id;
            g_propseen[h].key = key;
            g_propseen[h].val = v;
        }
        break;
    }
    return v;
}

static void install_prop_trace(HMODULE game)
{
    const char *s = getenv("LON_TRACE_PROP");
    while (s && *s && g_ntrace_keys < 32) {
        g_trace_keys[g_ntrace_keys++] = atoi(s);
        s = strchr(s, ',');
        if (s) s++;
    }
    if (g_ntrace_keys)
        g_propget_orig = hook_through(game, PROPGET_RVA, PROPGET_PROLOGUE, sizeof PROPGET_PROLOGUE,
                                      (void *)hook_propget, "trace: card property getter");
}

static void install_trace_hooks(HMODULE game)
{
    install_prop_trace(game);
    static const unsigned char dd[] = { 0x6a, 0xff, 0x68, 0x72, 0x5d, 0x5c, 0x10 };
    static const unsigned char jc[] = { 0x8d, 0x44, 0x24, 0x04, 0x50, 0x83, 0xc1, 0x2c };
    static const unsigned char st[] = { 0x6a, 0xff, 0x64, 0xa1, 0x00, 0x00, 0x00, 0x00 };
    static const unsigned char lg[] = { 0x55, 0x8b, 0xec, 0x83, 0xe4, 0xf8, 0x6a, 0xff };
    if (!getenv("LON_TRACE_TOURNEY")) return;
    g_settourney_orig = hook_through(game, 0x6b560, st, sizeof st, (void *)hook_settourney,
                                     "trace: setTournamentTimer");
    g_lobbyget_orig = hook_through(game, 0x459b70, lg, sizeof lg, (void *)hook_lobbyget,
                                   "trace: lobby translator get");
    g_ddtrig_orig = hook_through(game, 0x3f1500, dd, sizeof dd, (void *)hook_ddtrig,
                                 "trace: dropdown handleActionTriggered");
    g_joinchoice_orig = hook_through(game, 0x145c30, jc, sizeof jc, (void *)hook_joinchoice,
                                     "trace: Join fee choice");
}

/* Log every exception that passes through, with the thrown C++ type and
 * the game-DLL return addresses found on the stack, for diagnosis. */
static LONG CALLBACK veh_logger(EXCEPTION_POINTERS *ep)
{
    EXCEPTION_RECORD *er = ep->ExceptionRecord;
    unsigned char *base = (unsigned char *)g_gameMod;
    DWORD *sp;
    int i, found = 0;

    if (er->ExceptionCode == 0x406D1388) return EXCEPTION_CONTINUE_SEARCH; /* thread naming */
    LOG("exception %08lx at %p (tick %lu)", er->ExceptionCode, er->ExceptionAddress, (unsigned long)GetTickCount());
    if (g_gamelog) { fprintf(g_gamelog, "%lu host: exception %08lx at %p\n", (unsigned long)GetTickCount(), (unsigned long)er->ExceptionCode, er->ExceptionAddress); fflush(g_gamelog); }

    if (er->ExceptionCode == 0xE06D7363 && er->NumberParameters >= 3) {
        /* MSVC ThrowInfo -> CatchableTypeArray -> first CatchableType -> TypeDescriptor */
        DWORD *ti = (DWORD *)er->ExceptionInformation[2];
        if (ti && !IsBadReadPtr(ti, 16)) {
            DWORD *cta = (DWORD *)ti[3];
            if (cta && !IsBadReadPtr(cta, 8) && cta[0] > 0) {
                DWORD *ct = (DWORD *)cta[1];
                if (ct && !IsBadReadPtr(ct, 8))
                    LOG("  C++ type: %s", (const char *)(ct[1] + 8));
            }
        }
    }

    sp = (DWORD *)ep->ContextRecord->Esp;
    for (i = 0; i < 4096 && found < 24; i++) {
        if (IsBadReadPtr(sp + i, 4)) break;
        if (sp[i] > (DWORD)base + 0x1000 && sp[i] < (DWORD)base + 0x5ef000) {
            LOG("  stack[%d] game+%05lx (%08lx)", i, sp[i] - (DWORD)base, sp[i]);
            found++;
        }
    }
    return EXCEPTION_CONTINUE_SEARCH;
}

/* The live server hostname is a string constant in the DLL that gets
 * copied during Initialize (used with ports 15782 and 15783).  Overwrite it
 * in place to point the client somewhere else. */
#define SERVER_NAME_RVA 0x62b8d8
static const char SERVER_NAME_ORIG[] = "lvsccg-02-01.station.sony.com";

static void patch_server_name(HMODULE game, const char *server)
{
    char *p = (char *)game + SERVER_NAME_RVA;
    DWORD old;
    if (strlen(server) >= sizeof SERVER_NAME_ORIG) {
        LOG("--server=%s is too long (max %u chars); ignoring", server,
            (unsigned)sizeof SERVER_NAME_ORIG - 1);
        return;
    }
    if (memcmp(p, SERVER_NAME_ORIG, sizeof SERVER_NAME_ORIG) != 0) {
        LOG("server name string not found; not patching");
        return;
    }
    VirtualProtect(p, sizeof SERVER_NAME_ORIG, PAGE_READWRITE, &old);
    memset(p, 0, sizeof SERVER_NAME_ORIG);
    memcpy(p, server, strlen(server));
    VirtualProtect(p, sizeof SERVER_NAME_ORIG, old, &old);
    LOG("server redirected to %s", server);
}

#define RESOLVE(mod, var, type, name) \
    do { if (!((var) = (type)(void *)GetProcAddress((mod), (name)))) { \
        LOG("missing export %s", (name)); return fail("Missing export: " name); } } while (0)

/* --hidden: never map the host window and skip compositing (game server).
 * --clicks=X,Y,MS;X,Y,MS...: left-click at game coordinates X,Y once MS
 * milliseconds have passed since the main window appeared (to log in and
 * close Player Tips without anyone at the window). */
static int g_hidden;
/* --frame-ms=N: sleep N ms between frames (a game server can run slower to
 * save CPU).  Default: wait up to 15 ms for input, which Qt's timer messages
 * cut short, so the loop runs as fast as those come. */
static DWORD g_frame_ms = 0;
#define MAX_AUTOCLICKS 16
static struct { int x, y; DWORD ms; } g_autoclicks[MAX_AUTOCLICKS];
static int g_n_autoclicks, g_next_autoclick;

static void parse_autoclicks(const char *s)
{
    while (*s && g_n_autoclicks < MAX_AUTOCLICKS) {
        int x, y, n = 0;
        unsigned ms;
        if (sscanf(s, "%d,%d,%u%n", &x, &y, &ms, &n) != 3) break;
        g_autoclicks[g_n_autoclicks].x = x;
        g_autoclicks[g_n_autoclicks].y = y;
        g_autoclicks[g_n_autoclicks].ms = ms;
        g_n_autoclicks++;
        s += n;
        if (*s == ';') s++;
    }
    LOG("%d auto-clicks", g_n_autoclicks);
}

static void run_autoclicks(void)
{
    if (!g_mainWin || g_next_autoclick >= g_n_autoclicks) return;
    if (GetTickCount() - g_mainTick < g_autoclicks[g_next_autoclick].ms) return;
    {
        int x = g_autoclicks[g_next_autoclick].x, y = g_autoclicks[g_next_autoclick].y;
        LOG("auto-click %d at (%d,%d)", g_next_autoclick, x, y);
        gs_click(x, y);
    }
    g_next_autoclick++;
}

int WINAPI WinMain(HINSTANCE inst, HINSTANCE prev, LPSTR cmdline, int show)
{
    char exePath[MAX_PATH], dir[MAX_PATH], logPath[MAX_PATH], *slash;
    char **argv;
    const char *user = NULL;
    const char *server_name = NULL, *tls_pin = NULL;
    int use_tls = 0;
    wchar_t title[96];
    int argc, i;
    HMODULE game, qtgui;
    WNDCLASSW wc;
    MSG msg;
    (void)prev; (void)cmdline;

    /* Work from the exe's folder: the game finds its data via argv[0]. */
    GetModuleFileNameA(NULL, exePath, MAX_PATH);
    strcpy(dir, exePath);
    slash = strrchr(dir, '\\');
    if (slash) *slash = 0;
    SetCurrentDirectoryA(dir);
    SetDllDirectoryA(dir);

    /* Host-only options: --log=FILE (log name in the client folder, default
     * lonhost.log), so several clients can run from one folder. */
    {
        const char *logName = "lonhost.log";
        for (i = 1; i < __argc; i++)
            if (strncmp(__argv[i], "--log=", 6) == 0) logName = __argv[i] + 6;
        snprintf(logPath, sizeof logPath, "%s\\%s", dir, logName);
    }
    g_log = fopen(logPath, "w");
    LOG("LoN host starting in %s", dir);
    {
        char gamelogPath[MAX_PATH + 16];
        snprintf(gamelogPath, sizeof gamelogPath, "%s", logPath);
        char *dot = strrchr(gamelogPath, '.');
        if (dot && !strchr(dot, '\\')) *dot = 0;
        strncat(gamelogPath, ".game.log", sizeof gamelogPath - strlen(gamelogPath) - 1);
        /* LON_GAMELOG=0: no game log (game servers under load: ~55 MB of
         * engine chatter per game with card play); LON_GAMELOG_MB=N: start
         * the file over once it passes N MB. */
        const char *gl = getenv("LON_GAMELOG"), *mb = getenv("LON_GAMELOG_MB");
        snprintf(g_gamelog_path, sizeof g_gamelog_path, "%s", gamelogPath);
        if (mb && atoi(mb) > 0) g_gamelog_max = (long)atoi(mb) * 1024 * 1024;
        if (!(gl && strcmp(gl, "0") == 0))
            g_gamelog = fopen(gamelogPath, "w");
        LOG("game log: %s%s", g_gamelog ? gamelogPath : "off (LON_GAMELOG=0)",
            g_gamelog_max ? " (size limit LON_GAMELOG_MB)" : "");
    }

    /* argv for the game.  argv[0] must be the game *folder*: the DLL builds
     * every resource and data path as argv[0] + "\" + name. */
    argv = (char **)calloc((size_t)__argc + 1, sizeof *argv);
    argv[0] = dir;
    for (argc = 1, i = 1; i < __argc; i++) {
        if (strncmp(__argv[i], "--log=", 6) == 0) continue;   /* host-only */
        if (strcmp(__argv[i], "--authority") == 0) { g_authority = 1; continue; }
        if (strcmp(__argv[i], "--gameserver") == 0) { g_authority = g_gameserver = 1; continue; }
        if (strcmp(__argv[i], "--hidden") == 0) { g_hidden = 1; continue; }
        if (strncmp(__argv[i], "--clicks=", 9) == 0) { parse_autoclicks(__argv[i] + 9); continue; }
        if (strncmp(__argv[i], "--frame-ms=", 11) == 0) { g_frame_ms = (DWORD)atoi(__argv[i] + 11); continue; }
        if (strcmp(__argv[i], "--tls") == 0) { use_tls = 1; continue; }
        if (strncmp(__argv[i], "--tls-pin=", 10) == 0) { use_tls = 1; tls_pin = __argv[i] + 10; continue; }
        if (strncmp(__argv[i], "--username=", 11) == 0) user = __argv[i] + 11;
        argv[argc++] = __argv[i];
    }
    argv[argc] = NULL;
    for (i = 0; i < argc; i++) LOG("argv[%d] = %s", i, argv[i]);

    game = LoadLibraryA("LegendsOfNorrath.dll");
    if (!game) return fail("Could not load LegendsOfNorrath.dll.\nPut LoNHost.exe in the client folder.");
    qtgui = GetModuleHandleA("QtGui4.dll");
    if (!qtgui) return fail("QtGui4.dll did not load with the game DLL.");
    patch_wa_assert(game);
    if (getenv("LON_TRACE_DELETELATER")) trace_deletelater(game);
    for (i = 1; i < argc; i++)
        if (strncmp(argv[i], "--server=", 9) == 0) { patch_server_name(game, argv[i] + 9); server_name = argv[i] + 9; }
    if (use_tls && !tls_install(game, server_name, tls_pin, logf_))
        return fail("TLS was asked for (--tls / --tls-pin=) but could not be set up; see the log.");
    g_gameMod = game;
    AddVectoredExceptionHandler(1, veh_logger);

    RESOLVE(game, pInitialize,           PFN_Initialize,           "Initialize");
    RESOLVE(game, pRunFrame,             PFN_RunFrame,             "RunFrame");
    RESOLVE(game, pShutdown,             PFN_Shutdown,             "Shutdown");
    RESOLVE(game, pGetWindows,           PFN_GetWindows,           "GetWindows");
    pGetWindowRepaintRects = (PFN_GetWindowRepaintRects)GetProcAddress(game, "GetWindowRepaintRects");
    RESOLVE(game, pGetWindowSurfaceData, PFN_GetWindowSurfaceData, "GetWindowSurfaceData");
    RESOLVE(game, pGetCurrentCursor,     PFN_GetCurrentCursor,     "GetCurrentCursor");
    RESOLVE(game, pOnMouseEvent,         PFN_OnMouseEvent,         "OnMouseEvent");
    RESOLVE(game, pOnMouseWheelEvent,    PFN_OnMouseWheelEvent,    "OnMouseWheelEvent");
    RESOLVE(game, pOnKeyEvent,           PFN_OnKeyEvent,           "OnKeyEvent");
    RESOLVE(game, pOnFocus,              PFN_OnFocus,              "OnFocus");

    RESOLVE(qtgui, qwFind,      PFN_QWidget_find, "?find@QWidget@@SAPAV1@PAUHWND__@@@Z");
    RESOLVE(qtgui, qwX,         PFN_QWidget_int,  "?x@QWidget@@QBEHXZ");
    RESOLVE(qtgui, qwY,         PFN_QWidget_int,  "?y@QWidget@@QBEHXZ");
    RESOLVE(qtgui, qwWidth,     PFN_QWidget_int,  "?width@QWidget@@QBEHXZ");
    RESOLVE(qtgui, qwHeight,    PFN_QWidget_int,  "?height@QWidget@@QBEHXZ");
    RESOLVE(qtgui, qwIsVisible, PFN_QWidget_bool, "?isVisible@QWidget@@QBE_NXZ");
    RESOLVE(qtgui, qwMove,      PFN_QWidget_move, "?move@QWidget@@QAEXHH@Z");
    RESOLVE(qtgui, qwWindowType, PFN_QWidget_int, "?windowType@QWidget@@QBE?AW4WindowType@Qt@@XZ");
    RESOLVE(qtgui, qwWinId,     PFN_QWidget_winId, "?winId@QWidget@@QBEPAUHWND__@@XZ");
    RESOLVE(qtgui, qaActivePopup, PFN_QApp_widget, "?activePopupWidget@QApplication@@SAPAVQWidget@@XZ");
    {   /* optional: widget-tree dump (F12) */
        HMODULE core = GetModuleHandleA("QtCore4.dll");
        qoChildren    = (PFN_QObject_children)(void *)GetProcAddress(core, "?children@QObject@@QBEABV?$QList@PAVQObject@@@@XZ");
        qoObjectName  = (PFN_QObject_objectName)(void *)GetProcAddress(core, "?objectName@QObject@@QBE?AVQString@@XZ");
        qsToLatin1    = (PFN_QString_toLatin1)(void *)GetProcAddress(core, "?toLatin1@QString@@QBE?AVQByteArray@@XZ");
        qbConstData   = (PFN_QByteArray_constData)(void *)GetProcAddress(core, "?constData@QByteArray@@QBEPBDXZ");
        qwMapToGlobal = (PFN_QWidget_mapToGlobal)(void *)GetProcAddress(qtgui, "?mapToGlobal@QWidget@@QBE?AVQPoint@@ABV2@@Z");
        g_qwidgetMeta = (const void *)GetProcAddress(qtgui, "?staticMetaObject@QWidget@@2UQMetaObject@@B");
        qgvScene     = (PFN_QGView_scene)(void *)GetProcAddress(qtgui, "?scene@QGraphicsView@@QBEPAVQGraphicsScene@@XZ");
        qgsItems     = (PFN_QGScene_items)(void *)GetProcAddress(qtgui, "?items@QGraphicsScene@@QBE?AV?$QList@PAVQGraphicsItem@@@@XZ");
        qgiIsVisible = (PFN_QGItem_bool)(void *)GetProcAddress(qtgui, "?isVisible@QGraphicsItem@@QBE_NXZ");
        qgiIsEnabled = (PFN_QGItem_bool)(void *)GetProcAddress(qtgui, "?isEnabled@QGraphicsItem@@QBE_NXZ");
        qgiSceneRect = (PFN_QGItem_rect)(void *)GetProcAddress(qtgui, "?sceneBoundingRect@QGraphicsItem@@QBE?AVQRectF@@XZ");
        qgiZValue    = (PFN_QGItem_double)(void *)GetProcAddress(qtgui, "?zValue@QGraphicsItem@@QBENXZ");
        qgiButtons   = (PFN_QGItem_flags)(void *)GetProcAddress(qtgui, "?acceptedMouseButtons@QGraphicsItem@@QBE?AV?$QFlags@W4MouseButton@Qt@@@@XZ");
        qgiToolTip   = (PFN_QGItem_string)(void *)GetProcAddress(qtgui, "?toolTip@QGraphicsItem@@QBE?AVQString@@XZ");
        if (!(qgsItems && qgiIsVisible && qgiIsEnabled && qgiSceneRect && qgiZValue && qgiButtons && qgiToolTip)) qgvScene = NULL;
        if (!(qoObjectName && qsToLatin1 && qbConstData && qwMapToGlobal && g_qwidgetMeta)) qoChildren = NULL;
    }

    memset(&wc, 0, sizeof wc);
    wc.style = CS_DBLCLKS;
    wc.lpfnWndProc = host_proc;
    wc.hInstance = inst;
    wc.hCursor = LoadCursor(NULL, IDC_ARROW);
    wc.lpszClassName = L"LoNHostWindow";
    RegisterClassW(&wc);

    {
        RECT r = { 0, 0, 1024, 768 };
        AdjustWindowRect(&r, HOST_STYLE, FALSE);
        /* "Legends of Norrath - NAME" when --username= is given, so test
         * scripts can tell several clients apart. */
        if (user) swprintf(title, 96, L"Legends of Norrath - %hs", user);
        else wcscpy(title, L"Legends of Norrath");
        g_host = CreateWindowW(L"LoNHostWindow", title,
                               HOST_STYLE, CW_USEDEFAULT, CW_USEDEFAULT,
                               r.right - r.left, r.bottom - r.top,
                               NULL, NULL, inst, NULL);
    }
    if (!g_host) return fail("CreateWindow failed.");
    if (!g_hidden) {
        ShowWindow(g_host, show);
        UpdateWindow(g_host);
    }

    LOG("calling Initialize");
    if (!pInitialize(argc, argv, g_host, &g_callbacks))
        return fail("Initialize() returned NULL.");
    LOG("Initialize ok");
    g_ready = 1;

    for (;;) {
        DWORD frame_start = GetTickCount();
        while (PeekMessageW(&msg, NULL, 0, 0, PM_REMOVE)) {
            if (msg.message == WM_QUIT) goto done;
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
        pRunFrame();
        authority_after_frame();
        run_autoclicks();
        if (g_hidden) refresh_windows();   /* finds the main window */
        else render();
        if (g_frame_ms) Sleep(g_frame_ms);
        else {
            /* ~60 fps pacing (session 43): waiting 15 ms for QS_ALLINPUT woke
             * on every posted/timer message, ~100 loops a second, each a
             * handful of Wine server calls (most of an idle client's CPU
             * once rendering was dirty-only).  Sleep out the rest of a 16 ms
             * slot; only real input (mouse/keys) ends the wait early.
             * Posted messages (Qt timers, socket notices) wait <= 16 ms. */
            DWORD spent = GetTickCount() - frame_start;
            if (spent < 16)
                MsgWaitForMultipleObjects(0, NULL, FALSE, 16 - spent, QS_INPUT);
        }
    }

done:
    LOG("shutting down");
    pShutdown();
    if (g_log) fclose(g_log);
    return 0;
}
