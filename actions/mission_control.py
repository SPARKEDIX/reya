# actions/mission_control.py
# Mission Mode voice tool — bahar recording + vapsi pe auto-Notion.
#
#   "mission start"   → phone recording shuru (ghar button se bhi hota hai)
#   "mission stop"    → recording roko
#   "mission status"  → phone + laptop dono ka haal
#   "mission lao"     → abhi kheench + process karo (lamba kaam, background me)
#   "mission debrief" → aakhri mission ki khaas baatein sunao
#   "mission list"    → saare missions ka hisaab

from core.mission import (
    latest_debrief, local_status, pull_and_process_all,
)


def _log(player, msg: str):
    print(f"[mission] {msg[:120]}")
    if player:
        try:
            player.write_log(f"[mission] {msg[:70]}")
        except Exception:
            pass


def _phone(op: str) -> str:
    try:
        from actions import companion_link as _cl
        if _cl.native_enabled():
            r = _cl.request("mission", {"op": op},
                            timeout=60 if op != "stop" else 150)
            return str(r.get("result", "ho gaya"))
    except Exception:
        pass
    from actions.termux_control import _request
    r = _request("mission", {"op": op}, timeout=60 if op != "stop" else 150)
    return str(r.get("result", "ho gaya"))


def mission_control(parameters: dict = None, response=None, player=None,
                    session_memory=None) -> str:
    params = parameters or {}
    action = str(params.get("action", "") or "").strip().lower()
    _log(player, f"action={action}")

    try:
        if action == "start":
            try:
                return "Mission start: " + _phone("start")
            except Exception as e:
                return (f"Phone se jud nahi paya, sir: {str(e)[:120]} "
                        "Ghar button (hara wala) se start kar lo.")

        if action == "stop":
            try:
                return "Mission stop: " + _phone("stop")
            except Exception as e:
                return (f"Phone se baat nahi hui, sir: {str(e)[:120]} "
                        "Ghar WiFi pe aake 'mission lao' bolna, data wahin milega.")

        if action == "status":
            try:
                ph = _phone("status")
            except Exception:
                ph = "phone se sampark nahi (shayad door ho ya agent band)."
            loc = local_status()
            pend = (f"{len(loc['pending'])} process hona baki" if loc["pending"]
                    else "sab process ho gaya")
            return f"Phone: {ph} | Laptop: {loc['missions']} missions, {pend}."

        if action == "pull":
            res = pull_and_process_all()
            if res.get("error"):
                return f"Kheench nahi paya, sir: {res['error']}"
            if not res.get("pulled"):
                return "Naya mission data nahi mila, sir — phone ghar WiFi pe hai?"
            names = ", ".join(res["processed"]) or "process me dikkat"
            return (f"Mission aa gaya, sir: {names}. Debrief ke liye "
                    "'mission debrief' bolo.")

        if action == "debrief":
            d = latest_debrief()
            return d if d else "Koi debrief nahi hai abhi, sir."

        if action == "list":
            loc = local_status()
            if not loc["missions"]:
                return "Koi mission record nahi hai abhi, sir."
            return (f"{loc['missions']} missions. Process baki: "
                    f"{', '.join(loc['pending']) or 'koi nahi'}. "
                    f"Ho gaye: {', '.join(loc['done']) or 'koi nahi'}.")

        return ("Mission action batao, sir: start / stop / status / "
                "pull (mission lao) / debrief / list.")
    except Exception as e:
        return f"Mission me dikkat, sir: {str(e)[:150]}"
