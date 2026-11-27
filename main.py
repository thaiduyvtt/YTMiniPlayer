import ctypes
import ctypes.wintypes as wintypes
import http.server
import json
import os
import re
import socketserver
import threading
import urllib.parse
import webview

# Pre-load .NET assemblies at import time so they are ready before the UI thread starts.
# Without this, the first 'import System.Windows.Forms' inside before_show takes ~360ms
# on the UI thread, making Windows briefly mark the window as "Not Responding".
_WinForms = None
_Drawing = None
_Action = None
_MemoryStream = None
try:
    import clr as _clr  # noqa: F401
    _clr.AddReference("System.Windows.Forms")
    _clr.AddReference("System.Drawing")
    import System.Windows.Forms as _WinForms  # noqa: E402
    import System.Drawing as _Drawing  # noqa: E402
    from System import Action as _Action  # noqa: E402
    from System.IO import MemoryStream as _MemoryStream  # noqa: E402
    del _clr
except Exception:
    pass


# ── Win32 constants & structs ────────────────────────────────────
GWL_STYLE = -16
GWLP_WNDPROC = -4

WS_MINIMIZEBOX = 0x00020000
WS_MAXIMIZEBOX = 0x00010000

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020

WM_SIZE = 0x0005
WM_CLOSE = 0x0010
WM_GETMINMAXINFO = 0x0024
WM_NCDESTROY = 0x0082
WM_NCHITTEST = 0x0084
WM_SIZING = 0x0214
WM_DPICHANGED = 0x02E0

WMSZ_LEFT = 1
WMSZ_RIGHT = 2
WMSZ_TOP = 3
WMSZ_TOPLEFT = 4
WMSZ_TOPRIGHT = 5
WMSZ_BOTTOM = 6
WMSZ_BOTTOMLEFT = 7
WMSZ_BOTTOMRIGHT = 8

VIDEO_ASPECT_RATIO = 16 / 9

SIZE_RESTORED = 0
SIZE_MAXIMIZED = 2

HTCLIENT = 1
HTLEFT = 10
HTRIGHT = 11
HTTOP = 12
HTTOPLEFT = 13
HTTOPRIGHT = 14
HTBOTTOM = 15
HTBOTTOMLEFT = 16
HTBOTTOMRIGHT = 17

MONITOR_DEFAULTTONEAREST = 2

RESIZE_BORDER = 4  # logical px edge resize strip around frameless window
CORNER_GRIP = 12   # logical px corner diagonal grip along the edge strip

PROMPT_SIZE = (500, 260)
PLAYER_DEFAULT_SIZE = (720, 420)
MIN_WINDOW_SIZE = (320, 180)

# Use a private WinDLL instance so configuring argtypes/restype cannot affect
# pywebview's own shared ctypes.windll.user32 calls.
user32 = ctypes.WinDLL("user32", use_last_error=False)
LRESULT = ctypes.c_ssize_t
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _MINMAXINFO(ctypes.Structure):
    _fields_ = [
        ("ptReserved", _POINT),
        ("ptMaxSize", _POINT),
        ("ptMaxPosition", _POINT),
        ("ptMinTrackSize", _POINT),
        ("ptMaxTrackSize", _POINT),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowLongW.restype = ctypes.c_long
user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
user32.SetWindowLongW.restype = ctypes.c_long
user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
user32.SetWindowLongPtrW.restype = ctypes.c_void_p
user32.CallWindowProcW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
user32.CallWindowProcW.restype = LRESULT
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.SetWindowPos.argtypes = [
    wintypes.HWND,
    wintypes.HWND,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
]
user32.SetWindowPos.restype = wintypes.BOOL
user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
user32.MonitorFromWindow.restype = wintypes.HANDLE
user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_MONITORINFO)]
user32.GetMonitorInfoW.restype = wintypes.BOOL
user32.IsZoomed.argtypes = [wintypes.HWND]
user32.IsZoomed.restype = wintypes.BOOL
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetWindowRect.restype = wintypes.BOOL
user32.GetDpiForWindow.argtypes = [wintypes.HWND]
user32.GetDpiForWindow.restype = wintypes.UINT
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
user32.PostMessageW.restype = wintypes.BOOL


APP_HTML = """<!DOCTYPE html>
<html lang="vi">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <meta name="referrer" content="strict-origin-when-cross-origin" />
  <title>YouTube Mini Player</title>
  <link rel="preconnect" href="https://www.youtube.com" crossorigin />
  <style>
    * {
      box-sizing: border-box;
      margin: 0;
      padding: 0;
    }
    html, body {
      width: 100%;
      height: 100%;
      background: #0f0f0f;
      color: #f1f1f1;
      font-family: "Segoe UI", system-ui, -apple-system, sans-serif;
      overflow: hidden;
      user-select: none;
    }
    body.prompt-mode {
      border: 1px solid #262626;
      display: flex;
      flex-direction: column;
    }
    body.player-mode {
      background: #000;
    }

    /* Top bar */
    #topbar {
      height: 34px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding-left: 12px;
      background: #141414;
      border-bottom: 1px solid #222;
      flex-shrink: 0;
      z-index: 10000;
    }
    body.player-mode #topbar {
      position: fixed;
      top: 0;
      left: 0;
      right: 0;
      height: 36px;
      border-bottom: none;
      background: linear-gradient(to bottom, rgba(0, 0, 0, 0.9), rgba(0, 0, 0, 0));
      transition: opacity 0.2s ease, transform 0.2s ease;
      will-change: opacity, transform;
      opacity: 1;
      transform: translateY(0);
    }
    body.player-mode #topbar.hidden {
      opacity: 0;
      transform: translateY(-100%);
      pointer-events: none;
      -webkit-app-region: no-drag;
    }
    body.player-mode #topbar.hidden * {
      -webkit-app-region: no-drag;
    }

    /* Thin hover strip at top edge so mouse entering top over iframe reveals topbar */
    #topTrigger {
      display: none;
    }
    body.player-mode #topTrigger {
      display: block;
      position: fixed;
      top: 0;
      left: 0;
      right: 0;
      height: 8px;
      z-index: 9999;
      background: transparent;
      -webkit-app-region: no-drag;
    }

    .drag-area {
      flex: 1;
      min-width: 24px;
      height: 100%;
      display: flex;
      align-items: center;
      gap: 8px;
      font-size: 12px;
      color: #ccc;
      cursor: default;
      overflow: hidden;
      white-space: nowrap;
      -webkit-app-region: drag;
    }
    .drag-title {
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .dot {
      width: 8px;
      height: 8px;
      border-radius: 50%;
      background: #ff0033;
      display: inline-block;
      flex-shrink: 0;
    }
    .win-btns {
      display: flex;
      height: 100%;
      align-items: center;
      flex-shrink: 0;
      -webkit-app-region: no-drag;
    }
    .win-btn {
      height: 100%;
      min-width: 34px;
      padding: 0 9px;
      border: none;
      background: transparent;
      color: rgba(255, 255, 255, 0.88);
      font-size: 12px;
      cursor: pointer;
      display: flex;
      align-items: center;
      justify-content: center;
      transition: background 0.12s, color 0.12s;
      white-space: nowrap;
      -webkit-app-region: no-drag;
    }
    .win-btn:hover:not(:disabled) {
      background: rgba(255, 255, 255, 0.15);
      color: #fff;
    }
    .win-btn:disabled {
      opacity: 0.42;
      cursor: not-allowed;
    }
    .win-btn.active {
      color: #3ea6ff;
      font-weight: 600;
    }
    .win-btn.adblock-on {
      color: #4ade80;
      font-weight: 600;
    }
    .win-btn.close:hover {
      background: #e81123;
      color: #fff;
    }
    .player-only {
      display: none;
    }
    body.player-mode .player-only {
      display: flex;
    }
    .playlist-only {
      display: none;
    }
    body.player-mode.has-playlist .playlist-only {
      display: flex;
    }

    /* Compact topbar on narrow mini-player sizes so all buttons stay reachable */
    @media (max-width: 560px) {
      body.player-mode #topbar {
        padding-left: 6px;
      }
      body.player-mode .drag-title {
        display: none;
      }
      body.player-mode .win-btn {
        min-width: 24px;
        padding: 0 5px;
        font-size: 11px;
      }
    }

    /* Prompt View */
    #promptView {
      flex: 1;
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 14px 20px;
      min-height: 0;
    }
    body.player-mode #promptView {
      display: none;
    }
    .card {
      width: 100%;
      max-width: 440px;
    }
    .title {
      font-size: 14px;
      font-weight: 600;
      margin-bottom: 10px;
      color: #ffffff;
    }
    .row {
      display: flex;
      gap: 8px;
    }
    input[type="text"] {
      flex: 1;
      min-width: 0;
      background: #181818;
      border: 1px solid #333;
      border-radius: 8px;
      color: #fff;
      font-size: 13px;
      padding: 9px 12px;
      outline: none;
      transition: border-color 0.15s;
      user-select: text;
      -webkit-app-region: no-drag;
    }
    input[type="text"]:focus {
      border-color: #3ea6ff;
    }
    .ok-btn {
      background: #ff0033;
      color: #fff;
      border: none;
      border-radius: 8px;
      padding: 0 18px;
      font-size: 13px;
      font-weight: 600;
      cursor: pointer;
      transition: background 0.15s;
      min-width: 60px;
      flex-shrink: 0;
      -webkit-app-region: no-drag;
    }
    .ok-btn:hover {
      background: #e0002d;
    }
    .ok-btn:active {
      transform: scale(0.98);
    }
    .error {
      margin-top: 8px;
      font-size: 12px;
      color: #ff6b6b;
      min-height: 16px;
    }
    .hint {
      margin-top: 6px;
      font-size: 11px;
      color: #888;
      line-height: 1.35;
    }
    @media (max-height: 210px) {
      #promptView {
        padding: 8px 14px;
      }
      .title {
        margin-bottom: 6px;
        font-size: 13px;
      }
      .hint {
        display: none;
      }
    }

    /* Player View */
    #playerView {
      display: none;
      width: 100vw;
      height: 100vh;
      position: relative;
      background: #000;
    }
    body.player-mode #playerView {
      display: block;
    }
    #ytPlayerWrap,
    #ytPlayerWrap iframe {
      width: 100%;
      height: 100%;
      border: none;
      display: block;
    }
    #embedFallback {
      display: none;
      position: fixed;
      inset: 0;
      background: rgba(10, 10, 10, 0.94);
      z-index: 9990;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      gap: 12px;
      padding: 24px;
      text-align: center;
      -webkit-app-region: no-drag;
    }
    #embedFallback.visible {
      display: flex;
    }
    #embedFallback p {
      font-size: 13px;
      color: #ddd;
      max-width: 360px;
      line-height: 1.45;
    }
    .fallback-actions {
      display: flex;
      gap: 8px;
      flex-wrap: wrap;
      justify-content: center;
    }
    .fallback-btn {
      background: #ff0033;
      color: #fff;
      border: none;
      border-radius: 8px;
      padding: 8px 16px;
      font-size: 13px;
      font-weight: 600;
      cursor: pointer;
    }
    .fallback-btn:hover {
      background: #e0002d;
    }
    .fallback-btn.secondary {
      background: #2b2b2b;
      color: #f1f1f1;
    }
    .fallback-btn.secondary:hover {
      background: #3a3a3a;
    }
  </style>
</head>
<body class="prompt-mode">
  <div id="topTrigger"></div>

  <div id="topbar">
    <div id="dragArea" class="drag-area">
      <span class="dot"></span>
      <span class="drag-title">YouTube Mini Player</span>
    </div>
    <div class="win-btns">
      <button id="adblockBtn" class="win-btn player-only adblock-on" type="button" title="Block Ads (On/Off)">Adblock: On</button>
      <button id="repeatBtn" class="win-btn player-only" type="button" title="Repeat Mode (Off -> Repeat Playlist -> Repeat 1 video)">Repeat: Off</button>
      <button id="shuffleBtn" class="win-btn player-only" type="button" title="Play randomly in playlist">Shuffle</button>
      <button id="stopPlaylistBtn" class="win-btn playlist-only" type="button" title="Change to another playlist">Turn off playlist</button>
      <button id="changeUrlBtn" class="win-btn player-only" type="button" title="Change link video/playlist (Ctrl+L)">Change link</button>
      <button id="minBtn" class="win-btn" type="button" title="Minimise">&#x2014;</button>
      <button id="maxBtn" class="win-btn player-only" type="button" title="Maximise">&#x25A1;</button>
      <button id="closeBtn" class="win-btn close" type="button" title="Close">&#x2715;</button>
    </div>
  </div>

  <div id="promptView">
    <div class="card">
      <div id="promptTitle" class="title">Enter link video / playlist YouTube</div>
      <form id="urlForm" class="row">
        <input
          id="urlInput"
          type="text"
          placeholder="https://www.youtube.com/watch?v=... or playlist"
          autofocus
          autocomplete="off"
        />
        <button id="okBtn" class="ok-btn" type="submit">OK</button>
      </form>
      <div id="error" class="error"></div>
      <div id="promptHint" class="hint">Hover the mouse over the top edge of the video to show the control bar (Adblock, Loop, Shuffle, Minimize).</div>
    </div>
  </div>

  <div id="playerView">
    <div id="ytPlayerWrap">
      <div id="ytPlayer"></div>
    </div>
    <div id="embedFallback">
      <p id="fallbackMsg">Failed to play though iFrame</p>
      <div class="fallback-actions">
        <button id="fallbackSingleBtn" class="fallback-btn secondary" type="button" style="display:none">Play single video</button>
        <button id="fallbackRetryBtn" class="fallback-btn secondary" type="button" style="display:none">Try again</button>
        <button id="fallbackBackBtn" class="fallback-btn" type="button">Type another link</button>
      </div>
    </div>
  </div>

  <script>
    const topbar = document.getElementById("topbar");
    const topTrigger = document.getElementById("topTrigger");
    const urlForm = document.getElementById("urlForm");
    const urlInput = document.getElementById("urlInput");
    const errorEl = document.getElementById("error");
    const embedFallback = document.getElementById("embedFallback");
    const fallbackMsg = document.getElementById("fallbackMsg");
    const fallbackSingleBtn = document.getElementById("fallbackSingleBtn");
    const fallbackRetryBtn = document.getElementById("fallbackRetryBtn");
    const fallbackBackBtn = document.getElementById("fallbackBackBtn");
    const ytPlayerWrap = document.getElementById("ytPlayerWrap");

    const adblockBtn = document.getElementById("adblockBtn");
    const repeatBtn = document.getElementById("repeatBtn");
    const shuffleBtn = document.getElementById("shuffleBtn");
    const stopPlaylistBtn = document.getElementById("stopPlaylistBtn");
    const changeUrlBtn = document.getElementById("changeUrlBtn");
    const minBtn = document.getElementById("minBtn");
    const maxBtn = document.getElementById("maxBtn");
    const closeBtn = document.getElementById("closeBtn");
    const promptTitle = document.getElementById("promptTitle");
    const promptHint = document.getElementById("promptHint");

    const DEFAULT_PROMPT_TITLE = "Enter link video / playlist YouTube";
    const DEFAULT_PROMPT_HINT = "Hover the mouse over the top edge of the video to show the control bar (Adblock, Loop, Shuffle, Minimize).";

    let ytReady = false;
    let ytLoadPromise = null;
    let player = null;
    let currentMedia = null;
    let playerMountSeq = 0;

    const state = {
      repeat: "off",
      shuffle: false,
      adblock: true,
      maximized: false,
    };

    const userModified = {
      repeat: false,
      shuffle: false,
      adblock: false,
    };
    let prefsSyncPromise = null;

    const compactQuery = window.matchMedia("(max-width: 560px)");

    function setMaximizedState(isMax) {
      state.maximized = !!isMax;
      maxBtn.innerHTML = state.maximized ? "&#x2752;" : "&#x25A1;";
      maxBtn.title = state.maximized ? "Restore default size" : "Zoom out";
    }
    window.__setMaximizedState = setMaximizedState;

    function updateControlButtons() {
      const compact = compactQuery.matches;
      if (state.repeat === "off") {
        repeatBtn.textContent = compact ? "Repeat" : "Repeat: Off";
        repeatBtn.classList.remove("active");
      } else if (state.repeat === "playlist") {
        repeatBtn.textContent = compact ? "Repeat:All" : "Repeat: Playlist";
        repeatBtn.classList.add("active");
      } else {
        repeatBtn.textContent = "Repeat: 1";
        repeatBtn.classList.add("active");
      }

      const hasPlaylist = !!(currentMedia && currentMedia.listId);
      document.body.classList.toggle("has-playlist", document.body.classList.contains("player-mode") && hasPlaylist);

      shuffleBtn.disabled = !hasPlaylist;
      shuffleBtn.title = hasPlaylist
        ? "Phát ngẫu nhiên trong playlist"
        : "Shuffle chỉ áp dụng cho playlist";
      shuffleBtn.textContent = compact
        ? (state.shuffle && hasPlaylist ? "Mix:On" : "Mix")
        : (state.shuffle && hasPlaylist ? "Shuffle: On" : "Shuffle");
      shuffleBtn.classList.toggle("active", state.shuffle && hasPlaylist);

      adblockBtn.textContent = compact
        ? (state.adblock ? "Ad:On" : "Ad:Off")
        : (state.adblock ? "Adblock: On" : "Adblock: Off");
      adblockBtn.classList.toggle("adblock-on", state.adblock);

      stopPlaylistBtn.textContent = compact ? "Turn off PL" : "Turn off playlist";
      changeUrlBtn.textContent = compact ? "Link" : "Change link";
    }
    compactQuery.addEventListener("change", updateControlButtons);

    function showFallback(message, { showSingle = false, showRetry = false } = {}) {
      fallbackMsg.textContent = message;
      fallbackSingleBtn.style.display = showSingle ? "inline-block" : "none";
      fallbackRetryBtn.style.display = showRetry ? "inline-block" : "none";
      embedFallback.classList.add("visible");
      showTopbar(true);
    }

    function hideFallback() {
      embedFallback.classList.remove("visible");
    }

    let ytApiResolve = null;

    window.onYouTubeIframeAPIReady = function () {
      ytReady = !!(window.YT && window.YT.Player);
      if (ytApiResolve) {
        const resolve = ytApiResolve;
        ytApiResolve = null;
        resolve(ytReady);
      }
    };

    function ensureYouTubeIframeApi() {
      if (ytReady && window.YT && window.YT.Player) {
        return Promise.resolve(true);
      }
      if (ytLoadPromise) {
        return ytLoadPromise;
      }

      ytLoadPromise = new Promise((resolve) => {
        const old = document.getElementById("ytIframeApiScript");
        if (old) old.remove();

        let settled = false;
        const finish = (ok) => {
          if (settled) return;
          settled = true;
          clearTimeout(timer);
          if (ytApiResolve === finish) ytApiResolve = null;
          if (!ok) ytLoadPromise = null;
          resolve(ok);
        };

        ytApiResolve = finish;
        const timer = setTimeout(() => finish(false), 10000);

        const script = document.createElement("script");
        script.id = "ytIframeApiScript";
        script.src = "https://www.youtube.com/iframe_api";
        script.async = true;
        script.onerror = () => finish(false);
        document.head.appendChild(script);
      });

      return ytLoadPromise;
    }

    function applyLoopSetting(targetPlayer = player) {
      if (!targetPlayer || typeof targetPlayer.setLoop !== "function") return;
      try {
        targetPlayer.setLoop(state.repeat === "playlist");
      } catch (_) {}
    }

    function applyShuffleSetting(targetPlayer = player) {
      if (!targetPlayer || typeof targetPlayer.setShuffle !== "function") return;
      if (currentMedia && currentMedia.listId) {
        try {
          targetPlayer.setShuffle(state.shuffle);
        } catch (_) {}
      }
    }

    function clearOsMediaSession() {
      try {
        if (navigator.mediaSession) {
          navigator.mediaSession.metadata = null;
          navigator.mediaSession.playbackState = "none";
        }
      } catch (_) {}
    }

    function destroyPlayer() {
      if (player) {
        try {
          if (typeof player.stopVideo === "function") player.stopVideo();
        } catch (_) {}
        try {
          if (typeof player.destroy === "function") player.destroy();
        } catch (_) {}
      }
      player = null;
      ytPlayerWrap.replaceChildren();
      clearOsMediaSession();
    }

    function getErrorMessage(code) {
      switch (code) {
        case 2:
          return "Recheck your Youtube link.";
        case 5:
          return "Try again or type another link.";
        case 100:
          return "Not available.";
        case 101:
        case 150:
        case 153:
        default:
          return "Blocked. Change another link.";
      }
    }

    async function mountPlayer(media) {
      const seq = ++playerMountSeq;
      let playbackPrefsApplied = false;
      currentMedia = media;
      hideFallback();
      updateControlButtons();

      if (!ytReady) {
        const ok = await ensureYouTubeIframeApi();
        if (seq !== playerMountSeq || !document.body.classList.contains("player-mode")) {
          return;
        }
        if (!ok || !window.YT || !window.YT.Player) {
          showFallback(
            "Cannot load Youtube playback. Please check your internet connection.",
            { showRetry: true }
          );
          return;
        }
      }

      destroyPlayer();
      const targetEl = document.createElement("div");
      targetEl.id = "ytPlayer";
      ytPlayerWrap.appendChild(targetEl);

      const playerVars = {
        autoplay: 1,
        controls: 1,
        rel: 0,
        playsinline: 1,
        enablejsapi: 1,
        origin: window.location.origin,
      };

      if (media.startSeconds && media.startSeconds > 0) {
        playerVars.start = media.startSeconds;
      }

      if (media.listId) {
        playerVars.listType = "playlist";
        playerVars.list = media.listId;
      }

      const applyPlaylistAndLoop = (target) => {
        applyLoopSetting(target);
        if (currentMedia && currentMedia.listId) {
          applyShuffleSetting(target);
        }
      };

      const config = {
        width: "100%",
        height: "100%",
        playerVars,
        events: {
          onReady: (e) => {
            if (seq !== playerMountSeq) return;
            applyPlaylistAndLoop(e.target);
            try { e.target.playVideo(); } catch (_) {}
          },
          onStateChange: (e) => {
            if (seq !== playerMountSeq) return;
            if (
              !playbackPrefsApplied &&
              (e.data === YT.PlayerState.CUED || e.data === YT.PlayerState.PLAYING)
            ) {
              playbackPrefsApplied = true;
              applyPlaylistAndLoop(e.target);
            }
            if (e.data === YT.PlayerState.ENDED) {
              if (state.repeat === "one") {
                if (currentMedia && currentMedia.listId && typeof e.target.getPlaylistIndex === "function") {
                  const idx = e.target.getPlaylistIndex();
                  if (idx >= 0) {
                    e.target.playVideoAt(idx);
                    return;
                  }
                }
                e.target.seekTo(0, true);
                e.target.playVideo();
              } else if (state.repeat === "playlist" && (!currentMedia || !currentMedia.listId)) {
                e.target.seekTo(0, true);
                e.target.playVideo();
              }
            }
          },
          onError: (e) => {
            if (seq !== playerMountSeq) return;
            const hasBoth = !!(currentMedia && currentMedia.videoId && currentMedia.listId);
            showFallback(getErrorMessage(e.data), {
              showSingle: hasBoth,
              showRetry: e.data === 5,
            });
          },
        },
      };

      if (media.videoId) {
        config.videoId = media.videoId;
      }

      try {
        player = new YT.Player("ytPlayer", config);
      } catch (_) {
        showFallback(
          "Cannot load Youtube playback. Try again or change another link.",
          { showRetry: true }
        );
      }
    }

    function waitForPywebview(timeoutMs = 3000) {
      if (window.pywebview && window.pywebview.api) {
        return Promise.resolve(true);
      }
      return new Promise((resolve) => {
        let done = false;
        const finish = (ok) => {
          if (done) return;
          done = true;
          clearTimeout(timer);
          window.removeEventListener("pywebviewready", onReady);
          resolve(ok);
        };
        const onReady = () => finish(true);
        const timer = setTimeout(() => finish(!!(window.pywebview && window.pywebview.api)), timeoutMs);
        window.addEventListener("pywebviewready", onReady, { once: true });
      });
    }

    function syncPreferencesFromApi() {
      if (prefsSyncPromise) return prefsSyncPromise;
      if (!(window.pywebview && window.pywebview.api && window.pywebview.api.get_preferences)) {
        return Promise.resolve();
      }
      prefsSyncPromise = window.pywebview.api.get_preferences()
        .then((prefs) => {
          if (!prefs) return;
          if (!userModified.adblock && typeof prefs.adblock === "boolean") {
            state.adblock = prefs.adblock;
          }
          if (!userModified.repeat && typeof prefs.repeat === "string") {
            state.repeat = prefs.repeat;
          }
          if (!userModified.shuffle && typeof prefs.shuffle === "boolean") {
            state.shuffle = prefs.shuffle;
          }
          updateControlButtons();
          if (player) {
            applyLoopSetting(player);
            if (state.shuffle) applyShuffleSetting(player);
          }
        })
        .catch(() => {});
      return prefsSyncPromise;
    }

    function enterPlayerMode(media) {
  currentMedia = media;
  document.body.classList.remove("prompt-mode");
  document.body.classList.add("player-mode");
  document.body.classList.toggle("has-playlist", !!(media && media.listId));
  if (window.pywebview && window.pywebview.api) {
    window.pywebview.api.set_player_size();
  }
  updateControlButtons();
  mountPlayer(media);
  showTopbar();
}

    function enterPromptMode({ clearInput = false, stoppedPlaylist = false } = {}) {
      playerMountSeq++;
      destroyPlayer();
      currentMedia = null;
      hideFallback();
      if (hideTimer) clearTimeout(hideTimer);
      topbar.classList.remove("hidden");
      document.body.classList.remove("player-mode", "has-playlist");
      document.body.classList.add("prompt-mode");
      errorEl.textContent = "";

      if (clearInput) {
        urlInput.value = "";
      }
      if (stoppedPlaylist) {
        promptTitle.textContent = "Disabled playlist — enter another playlist link";
        promptHint.textContent = "Options like Adblock, Repeat and Shuffle are currently reserved.";
      } else {
        promptTitle.textContent = DEFAULT_PROMPT_TITLE;
        promptHint.textContent = DEFAULT_PROMPT_HINT;
      }

      setMaximizedState(false);
      if (window.pywebview && window.pywebview.api) {
        window.pywebview.api.set_prompt_size();
      }
      setTimeout(() => {
        urlInput.focus();
        if (!clearInput) {
          urlInput.select();
        }
      }, 60);
    }
    window.__handleCtrlL = () => {
      if (document.body.classList.contains("player-mode")) {
        enterPromptMode();
      }
    };

    // Auto-hide topbar logic
    let hideTimer = null;
    let hoveringTopbar = false;

    function scheduleHide(delay) {
      if (hideTimer) clearTimeout(hideTimer);
      if (!document.body.classList.contains("player-mode")) return;
      if (embedFallback.classList.contains("visible")) return;
      hideTimer = setTimeout(() => {
        if (
          !hoveringTopbar &&
          !topbar.matches(":hover") &&
          !embedFallback.classList.contains("visible") &&
          document.body.classList.contains("player-mode")
        ) {
          topbar.classList.add("hidden");
        }
      }, delay);
    }

    function showTopbar(keepOpen = false) {
      topbar.classList.remove("hidden");
      if (keepOpen || hoveringTopbar || topbar.matches(":hover")) {
        if (hideTimer) clearTimeout(hideTimer);
      } else {
        scheduleHide(2000);
      }
    }

    topbar.addEventListener("mouseenter", () => {
      hoveringTopbar = true;
      if (hideTimer) clearTimeout(hideTimer);
      topbar.classList.remove("hidden");
    });

    topbar.addEventListener("mouseleave", () => {
      hoveringTopbar = false;
      scheduleHide(1200);
    });

    topTrigger.addEventListener("mouseenter", () => showTopbar(false));
    document.addEventListener("mouseleave", () => {
      hoveringTopbar = false;
      scheduleHide(250);
    });

    // Form submit
    let isSubmitting = false;
    urlForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (isSubmitting) return;
      errorEl.textContent = "";
      const url = urlInput.value.trim();
      if (!url) {
        errorEl.textContent = "Please enter Youtube link.";
        urlInput.focus();
        return;
      }
      isSubmitting = true;
      try {
        const bridgeOk = await waitForPywebview();
        if (!bridgeOk) {
          errorEl.textContent = "Intializing, please wait...";
          return;
        }
        await syncPreferencesFromApi();
        const res = await window.pywebview.api.parse_url(url);
        if (!res || !res.ok) {
          errorEl.textContent = (res && res.error) || "Unavailable link.";
          urlInput.focus();
          return;
        }
        enterPlayerMode(res.media);
      } finally {
        isSubmitting = false;
      }
    });

    // Topbar button actions
    repeatBtn.addEventListener("click", () => {
      userModified.repeat = true;
      if (state.repeat === "off") state.repeat = "playlist";
      else if (state.repeat === "playlist") state.repeat = "one";
      else state.repeat = "off";
      updateControlButtons();
      applyLoopSetting(player);
      if (window.pywebview && window.pywebview.api && window.pywebview.api.set_repeat_mode) {
        window.pywebview.api.set_repeat_mode(state.repeat);
      }
    });

    shuffleBtn.addEventListener("click", () => {
      if (shuffleBtn.disabled) return;
      userModified.shuffle = true;
      state.shuffle = !state.shuffle;
      updateControlButtons();
      applyShuffleSetting(player);
      if (window.pywebview && window.pywebview.api && window.pywebview.api.set_shuffle_enabled) {
        window.pywebview.api.set_shuffle_enabled(state.shuffle);
      }
    });

    adblockBtn.addEventListener("click", async () => {
      userModified.adblock = true;
      if (window.pywebview && window.pywebview.api) {
        state.adblock = await window.pywebview.api.toggle_adblock();
        updateControlButtons();
      }
    });

    stopPlaylistBtn.addEventListener("click", () => {
      enterPromptMode({ clearInput: true, stoppedPlaylist: true });
    });
    changeUrlBtn.addEventListener("click", () => enterPromptMode());
    fallbackBackBtn.addEventListener("click", () => enterPromptMode());
    fallbackRetryBtn.addEventListener("click", () => {
      if (currentMedia) mountPlayer(currentMedia);
    });
    fallbackSingleBtn.addEventListener("click", () => {
      if (currentMedia && currentMedia.videoId) {
        mountPlayer({
          videoId: currentMedia.videoId,
          listId: null,
          startSeconds: currentMedia.startSeconds || null,
        });
      }
    });

    minBtn.addEventListener("click", () => {
      if (window.pywebview && window.pywebview.api) {
        window.pywebview.api.minimize_window();
      }
    });
    maxBtn.addEventListener("click", () => {
      if (window.pywebview && window.pywebview.api) {
        window.pywebview.api.toggle_maximize();
      }
    });
    closeBtn.addEventListener("click", () => {
      if (navigator.sendBeacon) {
        navigator.sendBeacon("/__close");
      } else {
        fetch("/__close", { method: "POST", keepalive: true }).catch(() => {
          if (window.pywebview && window.pywebview.api) {
            window.pywebview.api.close_window();
          }
        });
      }
    });

    window.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "l") {
        e.preventDefault();
        if (document.body.classList.contains("player-mode")) {
          enterPromptMode();
        }
      }
    });

    // Preload YouTube IFrame API & sync persisted user preferences without blocking startup
    window.addEventListener("pywebviewready", () => {
      syncPreferencesFromApi();
      setTimeout(() => { ensureYouTubeIframeApi(); }, 0);
    }, { once: true });
  </script>
</body>
</html>
"""

APP_HTML_BYTES = APP_HTML.encode("utf-8")


AD_EXACT_HOSTS = (
    "doubleclick.net",
    "googlesyndication.com",
    "googleadservices.com",
    "google-analytics.com",
    "googletagmanager.com",
    "ads.youtube.com",
    "2mdn.net",
)

AD_PATH_PATTERNS = (
    "/api/stats/ads",
    "/pagead/",
    "/ptracking",
    "/get_midroll_info",
    "/pcs/activeview",
    "/youtubei/v1/player/ad_break",
    "ad_type=",
    "adformat=",
)

# Narrow WebView2 URL filters so non-ad video/image/script traffic stays 100% inside
# Chromium's native C++ network process with zero Python/UI-thread IPC overhead.
AD_URL_FILTERS = (
    "*://doubleclick.net/*",
    "*://*.doubleclick.net/*",
    "*://googlesyndication.com/*",
    "*://*.googlesyndication.com/*",
    "*://googleadservices.com/*",
    "*://*.googleadservices.com/*",
    "*://adservice.google.*/*",
    "*://google-analytics.com/*",
    "*://*.google-analytics.com/*",
    "*://googletagmanager.com/*",
    "*://*.googletagmanager.com/*",
    "*://ads.youtube.com/*",
    "*://2mdn.net/*",
    "*://*.2mdn.net/*",
    "https://youtube.com/api/stats/ads*",
    "https://*.youtube.com/api/stats/ads*",
    "https://youtube.com/pagead/*",
    "https://*.youtube.com/pagead/*",
    "https://youtube.com/ptracking*",
    "https://*.youtube.com/ptracking*",
    "https://youtube.com/get_midroll_info*",
    "https://*.youtube.com/get_midroll_info*",
    "https://youtube.com/pcs/activeview*",
    "https://*.youtube.com/pcs/activeview*",
    "https://youtube.com/youtubei/v1/player/ad_break*",
    "https://*.youtube.com/youtubei/v1/player/ad_break*",
    "https://youtube.com/*ad_type=*",
    "https://*.youtube.com/*ad_type=*",
    "https://youtube.com/*adformat=*",
    "https://*.youtube.com/*adformat=*",
    "https://youtube-nocookie.com/api/stats/ads*",
    "https://*.youtube-nocookie.com/api/stats/ads*",
    "https://youtube-nocookie.com/pagead/*",
    "https://*.youtube-nocookie.com/pagead/*",
    "https://youtube-nocookie.com/ptracking*",
    "https://*.youtube-nocookie.com/ptracking*",
    "https://youtube-nocookie.com/get_midroll_info*",
    "https://*.youtube-nocookie.com/get_midroll_info*",
    "https://youtube-nocookie.com/pcs/activeview*",
    "https://*.youtube-nocookie.com/pcs/activeview*",
    "https://youtube-nocookie.com/youtubei/v1/player/ad_break*",
    "https://*.youtube-nocookie.com/youtubei/v1/player/ad_break*",
    "https://youtube-nocookie.com/*ad_type=*",
    "https://*.youtube-nocookie.com/*ad_type=*",
    "https://youtube-nocookie.com/*adformat=*",
    "https://*.youtube-nocookie.com/*adformat=*",
)

_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,20}$")
_LIST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{2,128}$")
_TIMESTAMP_RE = re.compile(r"^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s?)?$", re.IGNORECASE)
_ADSERVICE_GOOGLE_RE = re.compile(r"^(?:[a-z0-9-]+\.)*adservice\.google\.[a-z.]+$")

_ALLOWED_HOSTS = frozenset(
    {
        "youtube.com",
        "youtu.be",
        "music.youtube.com",
        "gaming.youtube.com",
        "youtube-nocookie.com",
    }
)


def _host_matches_domain(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def is_ad_url(uri: str) -> bool:
    try:
        parsed = urllib.parse.urlsplit(uri)
    except ValueError:
        return False

    host = (parsed.hostname or "").lower()
    if not host:
        return False

    if any(_host_matches_domain(host, domain) for domain in AD_EXACT_HOSTS):
        return True
    if _ADSERVICE_GOOGLE_RE.match(host):
        return True

    if _host_matches_domain(host, "youtube.com") or _host_matches_domain(
        host, "youtube-nocookie.com"
    ):
        path_and_query = parsed.path.lower()
        if parsed.query:
            path_and_query += "?" + parsed.query.lower()
        if any(pat in path_and_query for pat in AD_PATH_PATTERNS):
            return True
    return False


def parse_youtube_timestamp(raw: str | None) -> int | None:
    if not raw:
        return None
    val = raw.strip()
    if not val:
        return None
    if val.isdigit():
        secs = int(val)
        return secs if secs > 0 else None
    m = _TIMESTAMP_RE.match(val)
    if not m or not any(m.groups()):
        return None
    hours = int(m.group(1) or 0)
    minutes = int(m.group(2) or 0)
    seconds = int(m.group(3) or 0)
    total = hours * 3600 + minutes * 60 + seconds
    return total if total > 0 else None


def parse_youtube_media(raw_url: str) -> dict | None:
    url = raw_url.strip()
    if not url:
        return None

    scheme_match = re.match(r"^([a-zA-Z][a-zA-Z0-9+.-]*)://", url)
    if scheme_match:
        if scheme_match.group(1).lower() not in ("http", "https"):
            return None
    elif re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", url):
        return None
    else:
        url = "https://" + url

    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return None

    host = (parsed.hostname or "").lower()
    while host.startswith(("www.", "m.")):
        host = host[4:] if host.startswith("www.") else host[2:]

    if host not in _ALLOWED_HOSTS:
        return None

    qs = urllib.parse.parse_qs(parsed.query)
    frag_qs = urllib.parse.parse_qs(parsed.fragment) if "=" in parsed.fragment else {}
    list_id = qs["list"][0].strip() if qs.get("list") else None
    if list_id and not _LIST_ID_RE.match(list_id):
        list_id = None

    path = parsed.path.rstrip("/") or "/"
    parts = [p for p in path.split("/") if p]
    video_id = None

    if host == "youtu.be":
        if parts:
            video_id = parts[0]
    elif parts and parts[0] in ("shorts", "live", "embed", "v", "e", "vi"):
        if len(parts) >= 2 and parts[1] != "videoseries":
            video_id = parts[1]
    elif path == "/watch" and qs.get("v"):
        video_id = qs["v"][0]
    elif path == "/playlist":
        video_id = None

    if video_id is not None:
        video_id = video_id.strip()
        if not _VIDEO_ID_RE.match(video_id):
            video_id = None

    if not video_id and not list_id:
        return None

    raw_ts = (
        (qs.get("t") or qs.get("start") or frag_qs.get("t") or frag_qs.get("start") or [None])[0]
    )
    start_seconds = parse_youtube_timestamp(raw_ts)

    return {
        "videoId": video_id,
        "listId": list_id,
        "startSeconds": start_seconds,
    }


def _make_handler(on_close_request):
    class QuietHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            req_path = self.path.split("?", 1)[0]
            if req_path == "/favicon.ico":
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if req_path != "/":
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(APP_HTML_BYTES)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
            self.end_headers()
            self.wfile.write(APP_HTML_BYTES)

        def do_POST(self) -> None:
            req_path = self.path.split("?", 1)[0]
            if req_path == "/__close":
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers()
                on_close_request()
                return
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format: str, *args) -> None:
            return

    return QuietHandler


def start_local_server(on_close_request) -> tuple[socketserver.ThreadingTCPServer, int]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(on_close_request))
    server.daemon_threads = True
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def _get_dpi_scale(form) -> float:
    try:
        dpi = user32.GetDpiForWindow(form.Handle.ToInt64())
        if dpi > 0:
            return dpi / 96.0
    except Exception:
        pass
    if hasattr(form, "DeviceDpi") and form.DeviceDpi > 0:
        return form.DeviceDpi / 96.0
    return 1.0


def _winforms():
    if _WinForms is not None:
        return _WinForms
    import System.Windows.Forms as WinForms

    return WinForms


def _drawing():
    if _Drawing is not None:
        return _Drawing
    import System.Drawing as Drawing

    return Drawing


def _update_maximized_bounds(form) -> None:
    try:
        WinForms = _winforms()
        Drawing = _drawing()

        wa = WinForms.Screen.FromControl(form).WorkingArea
        form.MaximizedBounds = Drawing.Rectangle(wa.X, wa.Y, wa.Width, wa.Height)
    except Exception:
        pass


def _sync_form_padding(form) -> None:
    try:
        if form.IsDisposed:
            return
        WinForms = _winforms()

        is_max = form.WindowState == WinForms.FormWindowState.Maximized
        target = 0 if is_max else max(3, round(RESIZE_BORDER * _get_dpi_scale(form)))
        if form.Padding.Left != target:
            form.Padding = WinForms.Padding(target)
    except Exception:
        pass


def _resize_form_logical(form, width: int, height: int, clamp_to_screen: bool = True) -> None:
    """Safely restore if needed and resize WinForms Form in logical pixels on UI thread."""
    WinForms = _winforms()
    Drawing = _drawing()

    if form.WindowState == WinForms.FormWindowState.Maximized:
        form.WindowState = WinForms.FormWindowState.Normal

    scale = _get_dpi_scale(form)
    phys_w = round(width * scale)
    phys_h = round(height * scale)

    if clamp_to_screen:
        wa = WinForms.Screen.FromControl(form).WorkingArea
        phys_w = min(phys_w, wa.Width)
        phys_h = min(phys_h, wa.Height)
        x = max(wa.X, min(form.Left, wa.Right - phys_w))
        y = max(wa.Y, min(form.Top, wa.Bottom - phys_h))
        form.Location = Drawing.Point(x, y)

    form.Size = Drawing.Size(phys_w, phys_h)
    _sync_form_padding(form)


_VALID_REPEAT_MODES = ("off", "playlist", "one")


class Api:
    def __init__(self, prefs_path: str | None = None) -> None:
        # Must stay underscore-prefixed so pywebview's JS bridge serializer
        # does not recursively crawl Window -> WinForms native -> AccessibilityObject.Bounds.Empty...
        self._window: webview.Window | None = None
        self._prefs_path = prefs_path
        self._prefs_lock = threading.Lock()
        self.adblock_enabled = True
        self.repeat_mode = "off"
        self.shuffle_enabled = False
        self._player_size = PLAYER_DEFAULT_SIZE
        self._in_player_mode = False
        if prefs_path:
            self._load_preferences()

    def _load_preferences(self) -> None:
        if not self._prefs_path or not os.path.isfile(self._prefs_path):
            return
        try:
            with open(self._prefs_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict):
                return
            if isinstance(data.get("adblock"), bool):
                self.adblock_enabled = data["adblock"]
            if data.get("repeat") in _VALID_REPEAT_MODES:
                self.repeat_mode = data["repeat"]
            if isinstance(data.get("shuffle"), bool):
                self.shuffle_enabled = data["shuffle"]
            ps = data.get("playerSize")
            if (
                isinstance(ps, list)
                and len(ps) == 2
                and all(isinstance(v, (int, float)) for v in ps)
            ):
                self._player_size = (
                    max(MIN_WINDOW_SIZE[0], round(ps[0])),
                    max(MIN_WINDOW_SIZE[1], round(ps[1])),
                )
        except Exception:
            pass

    def _save_preferences(self) -> None:
        if not self._prefs_path:
            return
        with self._prefs_lock:
            payload = {
                "adblock": self.adblock_enabled,
                "repeat": self.repeat_mode,
                "shuffle": self.shuffle_enabled,
                "playerSize": list(self._player_size),
            }
            try:
                parent = os.path.dirname(self._prefs_path)
                if parent:
                    os.makedirs(parent, exist_ok=True)
                tmp_path = f"{self._prefs_path}.tmp"
                with open(tmp_path, "w", encoding="utf-8") as fh:
                    json.dump(payload, fh)
                os.replace(tmp_path, self._prefs_path)
            except Exception:
                pass

    def _run_on_ui(self, fn) -> None:
        win = self._window
        form = getattr(win, "native", None) if win else None
        if form is None or form.IsDisposed or not form.IsHandleCreated:
            return
        try:
            action_cls = _Action
            if action_cls is None:
                from System import Action as action_cls

            def _safe() -> None:
                if not form.IsDisposed:
                    fn()

            if form.InvokeRequired:
                form.BeginInvoke(action_cls(_safe))
            else:
                _safe()
        except Exception:
            pass

    def get_preferences(self) -> dict:
        return {
            "adblock": self.adblock_enabled,
            "repeat": self.repeat_mode,
            "shuffle": self.shuffle_enabled,
        }

    def set_repeat_mode(self, mode: str) -> str:
        if mode in _VALID_REPEAT_MODES:
            self.repeat_mode = mode
            self._save_preferences()
        return self.repeat_mode

    def set_shuffle_enabled(self, enabled: bool) -> bool:
        self.shuffle_enabled = bool(enabled)
        self._save_preferences()
        return self.shuffle_enabled

    def parse_url(self, raw_url: str) -> dict:
        media = parse_youtube_media(raw_url)
        if not media:
            return {
                "ok": False,
                "error": "Unavailable link. Please enter video or playlist YouTube link.",
            }
        return {"ok": True, "media": media}

    def toggle_adblock(self) -> bool:
        self.adblock_enabled = not self.adblock_enabled
        self._save_preferences()
        win = self._window
        if win is not None:
            self._run_on_ui(lambda: _apply_adblock_state(win, self.adblock_enabled))
        return self.adblock_enabled

    def set_player_size(self) -> None:
        self._in_player_mode = True
        w, h = self._player_size

        def _apply() -> None:
            win = self._window
            form = getattr(win, "native", None) if win else None
            if form is None or form.IsDisposed:
                return
            _resize_form_logical(form, w, h, clamp_to_screen=True)

        self._run_on_ui(_apply)

    def set_prompt_size(self) -> None:
        was_player_mode = self._in_player_mode
        self._in_player_mode = False

        def _apply() -> None:
            WinForms = _WinForms
            if WinForms is None:
                import System.Windows.Forms as WinForms

            win = self._window
            form = getattr(win, "native", None) if win else None
            if form is None or form.IsDisposed:
                return
            if was_player_mode and form.WindowState == WinForms.FormWindowState.Normal:
                scale = _get_dpi_scale(form)
                self._player_size = (
                    max(MIN_WINDOW_SIZE[0], round(form.Width / scale)),
                    max(MIN_WINDOW_SIZE[1], round(form.Height / scale)),
                )
                self._save_preferences()
            _resize_form_logical(form, PROMPT_SIZE[0], PROMPT_SIZE[1], clamp_to_screen=True)

        self._run_on_ui(_apply)

    def minimize_window(self) -> None:
        def _apply() -> None:
            WinForms = _WinForms
            if WinForms is None:
                import System.Windows.Forms as WinForms

            win = self._window
            form = getattr(win, "native", None) if win else None
            if form is not None and not form.IsDisposed:
                form.WindowState = WinForms.FormWindowState.Minimized

        self._run_on_ui(_apply)

    def toggle_maximize(self) -> None:
        def _apply() -> None:
            WinForms = _WinForms
            if WinForms is None:
                import System.Windows.Forms as WinForms

            win = self._window
            form = getattr(win, "native", None) if win else None
            if form is None or form.IsDisposed:
                return
            if form.WindowState == WinForms.FormWindowState.Maximized:
                form.WindowState = WinForms.FormWindowState.Normal
            else:
                _update_maximized_bounds(form)
                form.WindowState = WinForms.FormWindowState.Maximized

        self._run_on_ui(_apply)

    def close_window(self) -> None:
        # Post WM_CLOSE asynchronously after bridge call returns so pywebview's
        # evaluate_js callback doesn't race against WinForms Application.Exit().
        win = self._window
        form = getattr(win, "native", None) if win else None
        if form is not None and not form.IsDisposed and form.IsHandleCreated:
            hwnd = form.Handle.ToInt64()
            threading.Timer(0.05, lambda: user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)).start()


def _apply_adblock_state(window: webview.Window, enabled: bool) -> None:
    core = getattr(getattr(getattr(window, "native", None), "webview", None), "CoreWebView2", None)
    handler = getattr(window, "_adblock_handler", None)
    if core is None or handler is None:
        return

    try:
        from Microsoft.Web.WebView2.Core import CoreWebView2WebResourceContext

        currently_on = getattr(window, "_adblock_filters_active", False)
        if enabled and not currently_on:
            for pat in AD_URL_FILTERS:
                core.AddWebResourceRequestedFilter(pat, CoreWebView2WebResourceContext.All)
            core.WebResourceRequested += handler
            window._adblock_filters_active = True
        elif not enabled and currently_on:
            core.WebResourceRequested -= handler
            for pat in AD_URL_FILTERS:
                try:
                    core.RemoveWebResourceRequestedFilter(
                        pat, CoreWebView2WebResourceContext.All
                    )
                except Exception:
                    pass
            window._adblock_filters_active = False
    except Exception:
        pass


def _configure_core_webview2(window: webview.Window, api: Api) -> None:
    """Optimize WebView2 settings, enable native drag regions, and attach targeted adblocker."""
    if getattr(window, "_core_configured", False):
        return
    form = getattr(window, "native", None)
    wv = getattr(form, "webview", None)
    core = getattr(wv, "CoreWebView2", None)
    if core is None:
        return
    window._core_configured = True

    try:
        settings = core.Settings
        settings.IsNonClientRegionSupportEnabled = True
        settings.IsZoomControlEnabled = False
        settings.IsPinchZoomEnabled = False
        settings.IsStatusBarEnabled = False
    except Exception:
        pass

    # Remove pywebview's default wildcard filter and header-copying handlers when unused,
    # eliminating Python/UI-thread IPC overhead on every video segment, thumbnail, and asset.
    try:
        from Microsoft.Web.WebView2.Core import CoreWebView2WebResourceContext

        browser = getattr(form, "browser", None)
        if browser is not None:
            if len(window.events.request_sent) == 0:
                core.WebResourceRequested -= browser.on_web_resource_request
            if len(window.events.response_received) == 0:
                core.WebResourceResponseReceived -= browser.on_web_resource_response
        core.RemoveWebResourceRequestedFilter("*", CoreWebView2WebResourceContext.All)
    except Exception:
        pass

    env = core.Environment
    mem_stream_cls = _MemoryStream
    if mem_stream_cls is None:
        from System.IO import MemoryStream as mem_stream_cls

    def _on_request(sender, args) -> None:
        try:
            if not api.adblock_enabled:
                return
            uri = str(args.Request.Uri)
            # Skip non-http(s) URLs (blob:, data:, about:, etc.) to avoid COM errors
            if not uri.startswith(("http://", "https://")):
                return
            if is_ad_url(uri):
                # Use an empty MemoryStream (not None) to avoid WebView2 COM retry loops
                args.Response = env.CreateWebResourceResponse(
                    mem_stream_cls(), 403, "Blocked", ""
                )
        except Exception:
            pass

    window._adblock_handler = _on_request
    window._adblock_filters_active = False
    _apply_adblock_state(window, api.adblock_enabled)


def _install_window_subclass(window: webview.Window, api: Api) -> None:
    """
    Subclass WinForms Form via SetWindowLongPtrW(GWLP_WNDPROC) so frameless edge
    resizing (via a thin DPI-scaled Form.Padding) and taskbar-respecting maximize
    (WM_GETMINMAXINFO) work reliably at the Win32 level.
    """
    form = getattr(window, "native", None)
    if form is None or not form.IsHandleCreated or getattr(window, "_wndproc_ref", None):
        return

    hwnd = form.Handle.ToInt64()

    # Restore maximize/minimize style bits stripped by FormBorderStyle.None so
    # double-click caption, taskbar minimize/restore, and Win+Up/Down work natively.
    style = user32.GetWindowLongW(hwnd, GWL_STYLE)
    user32.SetWindowLongW(hwnd, GWL_STYLE, style | WS_MAXIMIZEBOX | WS_MINIMIZEBOX)
    user32.SetWindowPos(
        hwnd, 0, 0, 0, 0, 0, SWP_FRAMECHANGED | SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE
    )

    orig_proc = [None]
    last_is_max = [bool(user32.IsZoomed(hwnd))]
    action_cls = _Action

    def _post_padding_sync() -> None:
        if form.IsDisposed or not form.IsHandleCreated:
            return
        nonlocal_cls = action_cls
        if nonlocal_cls is None:
            from System import Action as nonlocal_cls
        form.BeginInvoke(nonlocal_cls(lambda: _sync_form_padding(form)))

    @WNDPROC
    def _wndproc(h: int, msg: int, wp: int, lp: int) -> int:
        # Guard: if orig_proc not yet set (should not happen after fix, but be defensive)
        if not orig_proc[0]:
            return user32.DefWindowProcW(h, msg, wp, lp)
        try:
            if msg == WM_SIZING and api._in_player_mode and not user32.IsZoomed(h):
                rc = ctypes.cast(lp, ctypes.POINTER(wintypes.RECT)).contents
                scale = _get_dpi_scale(form)
                pad_total = form.Padding.Left + form.Padding.Right
                min_w = round(MIN_WINDOW_SIZE[0] * scale)
                min_h = round(MIN_WINDOW_SIZE[1] * scale)

                w = max(min_w, rc.right - rc.left)
                h_px = max(min_h, rc.bottom - rc.top)
                inner_w = max(1, w - pad_total)
                inner_h = max(1, h_px - pad_total)

                if wp in (WMSZ_TOP, WMSZ_BOTTOM):
                    target_w = max(min_w, round(inner_h * VIDEO_ASPECT_RATIO) + pad_total)
                    target_h = h_px
                    rc.right = rc.left + target_w
                    if wp == WMSZ_TOP:
                        rc.top = rc.bottom - target_h
                    else:
                        rc.bottom = rc.top + target_h
                else:
                    target_w = w
                    target_h = max(min_h, round(inner_w / VIDEO_ASPECT_RATIO) + pad_total)
                    if wp in (WMSZ_LEFT, WMSZ_TOPLEFT, WMSZ_BOTTOMLEFT):
                        rc.left = rc.right - target_w
                    else:
                        rc.right = rc.left + target_w

                    if wp in (WMSZ_TOPLEFT, WMSZ_TOPRIGHT):
                        rc.top = rc.bottom - target_h
                    else:
                        rc.bottom = rc.top + target_h
                return 1
            if msg == WM_GETMINMAXINFO:
                res = user32.CallWindowProcW(orig_proc[0], h, msg, wp, lp)
                hmon = user32.MonitorFromWindow(h, MONITOR_DEFAULTTONEAREST)
                if hmon:
                    mi = _MONITORINFO()
                    mi.cbSize = ctypes.sizeof(_MONITORINFO)
                    if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                        mmi = ctypes.cast(lp, ctypes.POINTER(_MINMAXINFO)).contents
                        mmi.ptMaxPosition.x = mi.rcWork.left - mi.rcMonitor.left
                        mmi.ptMaxPosition.y = mi.rcWork.top - mi.rcMonitor.top
                        mmi.ptMaxSize.x = mi.rcWork.right - mi.rcWork.left
                        mmi.ptMaxSize.y = mi.rcWork.bottom - mi.rcWork.top
                return res

            if msg == WM_NCHITTEST:
                res = user32.CallWindowProcW(orig_proc[0], h, msg, wp, lp)
                if res == HTCLIENT and not user32.IsZoomed(h):
                    x = ctypes.c_short(lp & 0xFFFF).value
                    y = ctypes.c_short((lp >> 16) & 0xFFFF).value
                    rect = wintypes.RECT()
                    if user32.GetWindowRect(h, ctypes.byref(rect)):
                        scale = _get_dpi_scale(form)
                        border = max(3, round(RESIZE_BORDER * scale))
                        corner = max(12, round(CORNER_GRIP * scale))

                        in_left = x < rect.left + border
                        in_right = x >= rect.right - border
                        in_top = y < rect.top + border
                        in_bottom = y >= rect.bottom - border

                        if in_top or in_bottom or in_left or in_right:
                            near_left = x < rect.left + corner
                            near_right = x >= rect.right - corner
                            near_top = y < rect.top + corner
                            near_bottom = y >= rect.bottom - corner

                            if (in_top and near_left) or (in_left and near_top):
                                return HTTOPLEFT
                            if (in_top and near_right) or (in_right and near_top):
                                return HTTOPRIGHT
                            if (in_bottom and near_left) or (in_left and near_bottom):
                                return HTBOTTOMLEFT
                            if (in_bottom and near_right) or (in_right and near_bottom):
                                return HTBOTTOMRIGHT
                            if in_top:
                                return HTTOP
                            if in_bottom:
                                return HTBOTTOM
                            if in_left:
                                return HTLEFT
                            if in_right:
                                return HTRIGHT
                return res

            if msg == WM_SIZE:
                res = user32.CallWindowProcW(orig_proc[0], h, msg, wp, lp)
                is_max = wp == SIZE_MAXIMIZED
                if (wp in (SIZE_RESTORED, SIZE_MAXIMIZED)) and is_max != last_is_max[0]:
                    last_is_max[0] = is_max
                    _post_padding_sync()
                return res

            if msg == WM_DPICHANGED:
                res = user32.CallWindowProcW(orig_proc[0], h, msg, wp, lp)
                _post_padding_sync()
                return res

            if msg == WM_NCDESTROY:
                prev = orig_proc[0]
                user32.SetWindowLongPtrW(h, GWLP_WNDPROC, prev)
                window._wndproc_ref = None
                return user32.CallWindowProcW(prev, h, msg, wp, lp)
        except Exception:
            pass

        return user32.CallWindowProcW(orig_proc[0], h, msg, wp, lp)

    window._wndproc_ref = _wndproc
    orig_proc[0] = user32.SetWindowLongPtrW(
        hwnd, GWLP_WNDPROC, ctypes.cast(_wndproc, ctypes.c_void_p).value
    )

    # Only call resize/bounds AFTER orig_proc is set so any WM_SIZE/WM_GETMINMAXINFO
    # messages triggered by the resize have a valid orig_proc to forward to.
    _update_maximized_bounds(form)
    _resize_form_logical(form, PROMPT_SIZE[0], PROMPT_SIZE[1], clamp_to_screen=False)


def on_before_show(window: webview.Window, api: Api) -> None:
    """Runs synchronously on the UI thread right before the WinForms window is shown."""
    webview.settings["DRAG_REGION_SELECTOR"] = ".__never_match_anything__"

    form = getattr(window, "native", None)
    if form is None:
        return

    _install_window_subclass(window, api)

    wv = getattr(form, "webview", None)
    if wv is None:
        return

    def _on_core_ready(sender, args) -> None:
        if args is None or getattr(args, "IsSuccess", True):
            _configure_core_webview2(window, api)

    if getattr(wv, "CoreWebView2", None) is not None:
        _configure_core_webview2(window, api)
    else:
        wv.CoreWebView2InitializationCompleted += _on_core_ready

    # Allow Ctrl+L shortcut to return to prompt mode even when focus is inside the YouTube iframe
    try:
        WinForms = _winforms()

        def _on_keydown(sender, e) -> None:
            if e.Control and not e.Alt and e.KeyCode == WinForms.Keys.L:
                core = getattr(wv, "CoreWebView2", None)
                if core is not None:
                    core.ExecuteScriptAsync("window.__handleCtrlL && window.__handleCtrlL();")

        wv.KeyDown += _on_keydown
    except Exception:
        pass


def _sync_max_button(window: webview.Window, maximized: bool) -> None:
    form = getattr(window, "native", None)
    if form is None or form.IsDisposed or not form.IsHandleCreated:
        return
    try:
        action_cls = _Action
        if action_cls is None:
            from System import Action as action_cls

        def _update() -> None:
            if form.IsDisposed:
                return
            _update_maximized_bounds(form)
            _sync_form_padding(form)
            core = getattr(getattr(form, "webview", None), "CoreWebView2", None)
            if core is not None:
                val = "true" if maximized else "false"
                core.ExecuteScriptAsync(
                    f"window.__setMaximizedState && window.__setMaximizedState({val});"
                )

        if form.InvokeRequired:
            form.BeginInvoke(action_cls(_update))
        else:
            _update()
    except Exception:
        pass


def _configure_webview2_browser_args() -> str:
    """
    Disable Chromium's OS SMTC integration (HardwareMediaKeyHandling, MediaSessionService)
    while keeping ElasticOverscroll disabled.
    Prevents Windows GSMTC consumers (such as JPSoftworks.MediaControlsExtension.MediaHost.exe)
    from crashing with GetPlaybackInfo timeouts / AccessViolation / 0xC0000409 when WebView2
    destroys or switches embedded media pipelines.
    """
    required_disabled = [
    "ElasticOverscroll",
    "HardwareMediaKeyHandling",
    "MediaSessionService",
    "GlobalMediaControls",
]
    raw = os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "").strip()
    tokens = raw.split() if raw else []
    merged_disabled: list[str] = []
    kept_tokens: list[str] = []

    for tok in tokens:
        if tok.startswith("--disable-features="):
            for feat in tok.split("=", 1)[1].split(","):
                f = feat.strip()
                if f and f not in merged_disabled:
                    merged_disabled.append(f)
        else:
            kept_tokens.append(tok)

    for feat in required_disabled:
        if feat not in merged_disabled:
            merged_disabled.append(feat)

    kept_tokens.append("--disable-features=" + ",".join(merged_disabled))
    value = " ".join(kept_tokens)
    os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = value
    return value


def main() -> None:
    _configure_webview2_browser_args()
    storage_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".webview_data")
    prefs_path = os.path.join(storage_dir, "prefs.json")
    api = Api(prefs_path=prefs_path)

    def _close_from_http() -> None:
        win = api._window
        form = getattr(win, "native", None) if win else None
        if form is not None and not form.IsDisposed and form.IsHandleCreated:
            try:
                action_cls = _Action
                if action_cls is None:
                    from System import Action as action_cls

                form.BeginInvoke(action_cls(form.Close))
            except Exception:
                pass

    server, port = start_local_server(_close_from_http)

    # Disable pywebview's JS-based drag selector as well as easy_drag, and keep external links in default browser
    webview.settings["DRAG_REGION_SELECTOR"] = ".__never_match_anything__"
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True

    window = webview.create_window(
        title="YouTube Mini Player",
        url=f"http://127.0.0.1:{port}/",
        js_api=api,
        width=PROMPT_SIZE[0],
        height=PROMPT_SIZE[1],
        min_size=MIN_WINDOW_SIZE,
        resizable=True,
        on_top=True,
        frameless=True,
        easy_drag=False,
        background_color="#0f0f0f",
    )
    api._window = window
    window.events.before_show += lambda: on_before_show(window, api)
    window.events.maximized += lambda: _sync_max_button(window, True)
    window.events.restored += lambda: _sync_max_button(window, False)

    try:
        webview.start(
            gui="edgechromium",
            private_mode=False,
            storage_path=storage_dir,
        )
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
