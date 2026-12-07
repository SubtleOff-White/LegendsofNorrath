/*
 * lon_api.h - host interface of LegendsOfNorrath.dll (2013 "in-game" build)
 *
 * Reconstructed by disassembling the DLL's exports.  The DLL is the whole
 * game; it expects a host process (originally EQ, EQ2, SWG, or the standalone
 * wrapper) to own the real window, drive the frame loop, composite the
 * game's Qt windows, and feed it input.
 *
 * Conventions verified from the disassembly:
 *   - All exports are __cdecl (plain `ret`).
 *   - All host callbacks are __stdcall (the DLL never pops their args).
 *   - Event type / button / modifier / key values are Qt 4 enum values.
 */
#ifndef LON_API_H
#define LON_API_H

#include <windows.h>

/* ---- Callbacks the host provides (copied by Initialize, 8 slots) -------- */
typedef struct LonHostCallbacks {
    /* +0x00 */ void (__stdcall *Slot0)(const char *latin1);          /* 1 string; purpose TBD */
    /* +0x04 */ void (__stdcall *Slot1)(const char *a, const char *b); /* 2 strings; purpose TBD */
    /* +0x08 */ void (__stdcall *LoadSound)(const void *data, int size, int flag); /* raw file bytes */
    /* +0x0c */ void (__stdcall *LoadMusic)(const void *data, int size, int flag); /* raw file bytes */
    /* +0x10 */ void (__stdcall *SetSoundVolume)(float v);
    /* +0x14 */ void (__stdcall *SetMusicVolume)(float v);
    /* +0x18 */ void (__stdcall *StopAudio)(void);                     /* no args; called on stop/close */
    /* +0x1c */ void (__stdcall *Slot7)(void);                         /* no call site found */
} LonHostCallbacks;

/* ---- Exports ------------------------------------------------------------ */
/* argc/argv: argv[0] must live in the client folder; resources (*.rcc,
 * locale/, *.qm) are located relative to it.  Recognised options:
 *   --lang=xx  --host=  --sessionID=  --ticket=  --username=  --character=
 *   --characterID=  --realm=  --challenge=  --post-login=  -stage  -test
 * hostWnd: the host's window; Qt treats its client area as the desktop.   */
typedef void *(__cdecl *PFN_Initialize)(int argc, char **argv, HWND hostWnd,
                                        const LonHostCallbacks *cb);
typedef void  (__cdecl *PFN_RunFrame)(void);
typedef void  (__cdecl *PFN_Shutdown)(void);

/* Fills out[] with top-level Qt window handles; returns the total count. */
typedef int   (__cdecl *PFN_GetWindows)(HWND *out, int max);
/* Raster surface of a top-level window.  Calling it also syncs and clears
 * the window's pending repaint region.  Meaning of a/b/c is checked at
 * run time (expected width / height / bytes-per-line). */
typedef int   (__cdecl *PFN_GetWindowSurfaceData)(HWND w, void **bits,
                                                  int *a, int *b, int *c);
/* Dirty rects (left, top, right, bottom); returns total count. */
typedef int   (__cdecl *PFN_GetWindowRepaintRects)(HWND w, RECT *out, int max);
typedef HWND  (__cdecl *PFN_GetCaptureWindow)(void);   /* Qt focus window */
typedef HCURSOR (__cdecl *PFN_GetCurrentCursor)(void);

/* type: 2 press, 3 release, 4 dblclick, 5 move.  x,y local to w; gx,gy in
 * host client coordinates.  button/buttons: Qt::MouseButton(s). */
typedef void  (__cdecl *PFN_OnMouseEvent)(HWND w, int type, int x, int y,
                                          int gx, int gy, int button,
                                          int buttons, int modifiers);
typedef void  (__cdecl *PFN_OnMouseWheelEvent)(HWND w, int x, int y, int gx,
                                               int gy, int delta, int buttons,
                                               int modifiers);
/* type: 6 press, 7 release.  Goes to QApplication::focusWidget().  If key
 * < 0x10000 it is also used as the event's text, so printable characters
 * should be sent as their Unicode value. Returns "accepted". */
typedef int   (__cdecl *PFN_OnKeyEvent)(int type, int key, int modifiers,
                                        unsigned scanCode, unsigned vk,
                                        unsigned nativeMods);
typedef void  (__cdecl *PFN_OnFocus)(HWND w, int gotFocus);
typedef void  (__cdecl *PFN_OnWindowStateChanged)(int state);   /* no-op */
typedef void  (__cdecl *PFN_SetVolume)(int channel, float v);   /* no-op */
typedef void  (__cdecl *PFN_OnSoundCompletion)(int id);
typedef void  (__cdecl *PFN_OnMusicCompletion)(void);
typedef void  (__cdecl *PFN_OnMMODisconnect)(void);
typedef void  (__cdecl *PFN_OnMMOSystemMessage)(const char *utf8);
typedef void  (__cdecl *PFN_OnMMOSoundLoaded)(int id);

/* Qt 4 constants */
enum {
    QT_MousePress = 2, QT_MouseRelease = 3, QT_MouseDblClick = 4, QT_MouseMove = 5,
    QT_KeyPress = 6, QT_KeyRelease = 7,
    QT_LeftButton = 1, QT_RightButton = 2, QT_MidButton = 4,
    QT_ShiftModifier = 0x02000000, QT_ControlModifier = 0x04000000,
    QT_AltModifier = 0x08000000,
};

#endif
