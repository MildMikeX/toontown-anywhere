"""Connects the page's touch controls (tta-ui.js) to the game: reads the control state every frame, drives the game through the
functions in webui_core.py, and tells the page what to show."""
import builtins
import base64
import json
import math
import platform
import struct
import time
import traceback

import webui_core as core

T = platform.window.tta


class _DeviceSettings:
    """The Device page of the sticker book (toontown/shtiker/OptionsPage.py) draws these rows; the page (tta-ui.js) keeps the values and does what
    a choice does (picture quality, smooth edges, the speed counter, other apps' audio, on-screen controls, keyboard keys, notifications)."""

    def rows(self):
        return json.loads(str(T.devRows()))

    def get(self, rowId):
        return str(T.devGet(rowId))

    def chatInsets(self):
        """Touch overlay extents in aspect2d units beyond the screen's safe anchors."""
        measure = getattr(T, 'chatInsets', None)
        return tuple(map(float, str(measure()).split(','))) if callable(measure) else (0.0, 0.0, 0.0)

    def set(self, rowId, value):
        T.devSet(rowId, str(value))

    def open(self, what):
        T.devOpen(str(what))

    def restart(self):
        T.devRestart()


try:
    if T.devRows is not None:           # an older page has no such rows: then the sticker book has no Device page
        builtins.ttaDevice = _DeviceSettings()
except BaseException:
    print("webui: device settings not available")
_state = {"vals": (0, 0, 0, 0, 0, 0, 0, 0), "cam": 0, "sprint": 0, "ui_at": 0.0, "ui": None, "tx_at": 0.0, "tx_on": False, "tx_in": 0, "tx_sub": 0}
try:
    core._hook_entries()            # remember the game's text boxes so the page's text bar can fill the focused one
except BaseException:
    print("webui: entry hook failed")
    print(traceback.format_exc())


_rc = {"since": 0.0, "tries": []}
_exit_manager = None


def _prepare_clean_exit():
    """Prepare the normal clean-disconnect message for the page to send even if
    a game task fails. Use the loaded DC schema and the transport's framing."""
    global _exit_manager
    b = getattr(builtins, "base", None)
    cr = getattr(b, "cr", None)
    manager = getattr(cr, "astronLoginManager", None)
    if manager is None or manager is _exit_manager:
        return
    packet = manager.dclass.clientFormatUpdate("requestCleanDisconnect", manager.doId, [])
    payload = bytes(packet.getMessage())
    header_size = cr.getTcpHeaderSize()
    if header_size == 2:
        payload = struct.pack("<H", len(payload)) + payload
    elif header_size == 4:
        payload = struct.pack("<I", len(payload)) + payload
    T.cleanExitPacket = base64.b64encode(payload).decode("ascii")
    _exit_manager = manager


def _auto_reconnect():
    """A phone drops the connection when the app is switched away from or the screen locks. When the player comes back and the game shows its
    "connection lost, try to connect again?" box, accept it for them (a few times at most), so they land back in Toontown."""
    try:
        if bool(getattr(T, "exiting", False)):
            return
        import builtins
        b = getattr(builtins, "base", None)
        cr = getattr(b, "cr", None) if b is not None else None
        fsm = getattr(cr, "loginFSM", None) if cr is not None else None
        st = fsm.getCurrentState() if fsm is not None else None
        if st is None or st.getName() != "noConnection":
            _rc["since"] = 0.0
            _rc["told"] = False
            return
        if not _rc.get("told"):
            # once per drop: did the server throw us out (and why), or did the connection just go?
            _rc["told"] = True
            print("webnet: closed, game shows lost connection: booted=%s %s" % (getattr(cr, "bootedIndex", None),
                                                                                  str(getattr(cr, "bootedText", "") or "")[:120]))
        if getattr(cr, "bootedIndex", None) in (100, 127, 152):       # thrown out on purpose (100: the same account signed in somewhere else): do not retry by ourselves
            return
        if str(platform.window.document.visibilityState) != "visible":
            return
        now = time.time()
        if not _rc["since"]:
            _rc["since"] = now
            return
        if now - _rc["since"] < 1.5:
            return
        _rc["tries"] = [t for t in _rc["tries"] if now - t < 180]
        if len(_rc["tries"]) >= 3:
            return
        _rc["tries"].append(now)
        _rc["since"] = 0.0
        box = getattr(cr, "lostConnectionBox", None)
        if box is not None:
            box.doneStatus = "ok"
        from direct.showbase.MessengerGlobal import messenger
        messenger.send("lostConnectionAck")
        try:
            T.recoverInput("reconnect")
        except BaseException:
            pass
        print("webui: reconnecting automatically")
    except BaseException:
        print("webui: auto reconnect failed")
        print(traceback.format_exc())


def _poll_actions(take_events):
    try:
        batch = str(take_events())
        if not batch:
            return
        events = json.loads(batch)
        if not isinstance(events, list) or len(events) > 32:
            raise ValueError("invalid Action batch")
        for edge, age in events:
            if type(edge) is not int or edge not in (-1, 0, 1) or not math.isfinite(age) or age < 0:
                raise ValueError("invalid Action edge")
        for edge, age in events:
            core.ui_action(edge == 1, age=age, canceled=edge == -1)
    except Exception:
        core.ui_action(False, canceled=True)
        print("webui: Action input discarded", traceback.format_exc(), flush=True)


def poll():
    if bool(getattr(T, "exiting", False)):
        core.ui_action(False, canceled=True)
        return
    try:
        _prepare_clean_exit()
    except BaseException:
        print("webui: clean exit preparation failed")
        print(traceback.format_exc())
    _auto_reconnect()
    try:
        take_action_events = getattr(T, "takeActionEvents", None)
        queued_action = callable(take_action_events)
        vals = tuple(int(x) for x in str(T.inp).split(","))
        if len(vals) == 8 and vals != _state["vals"]:
            old = _state["vals"]
            if vals[0:4] != old[0:4]:
                core.ui_move(*vals[0:4])
            if vals[4] != old[4]:
                core.ui_jump(vals[4])
            if not queued_action and vals[5] != old[5]:
                core.ui_action(vals[5])
            if vals[6] != old[6]:
                core.ui_pad(0, vals[6])
            if vals[7] != old[7]:
                core.ui_pad(1, vals[7])
            _state["vals"] = vals
        if queued_action:
            _poll_actions(take_action_events)
        try:
            j = str(T.joy)
            if j and j != _state.get("joy"):
                _state["joy"] = j
                a = j.split(",")
                core.ui_analog(int(a[0]) / 1000.0, int(a[1]) / 1000.0)
        except BaseException:
            pass
        cam = int(T.camN)
        while _state["cam"] < cam:
            _state["cam"] += 1
            core.ui_camera()
        sprint = int(getattr(T, "sprintN", 0) or 0)
        while _state["sprint"] < sprint:
            _state["sprint"] += 1
            core.ui_sprint()
        now = time.time()
        n_in = int(T.txtIn)
        if n_in != _state["tx_in"]:
            _state["tx_in"] = n_in
            core.ui_text_set(str(T.txtVal))
        n_sub = int(T.txtSub)
        if n_sub != _state["tx_sub"]:
            _state["tx_sub"] = n_sub
            core.ui_text_set(str(T.txtVal))
            core.ui_text_submit()
        if now - _state["tx_at"] > 0.12:
            _state["tx_at"] = now
            st = core.ui_text_state()
            on = st.startswith("1")
            if on != _state["tx_on"]:
                _state["tx_on"] = on
                try:
                    import builtins
                    b = builtins.base
                    print("webui: text", on, "win", b.win.getXSize(), b.win.getYSize(), "aspect2d scale", b.aspect2d.getScale())
                except BaseException:
                    pass
                T.setText(1 if on else 0, st[2:])
        if now - _state["ui_at"] > 0.25:
            _state["ui_at"] = now
            ui = (int(core.ui_controls_visible()), int(core.ui_action_available()), int(core.ui_tug_active()))
            if ui != _state["ui"]:
                _state["ui"] = ui
                T.setUI(*ui)
    except BaseException:
        print("webui: poll error")
        print(traceback.format_exc())
