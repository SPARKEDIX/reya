import asyncio
import importlib
import re
import threading
import time
import json
import sys
import traceback
from pathlib import Path

from ui import MomoUI
from agent.notify import get_notify_center, run_background, format_notification
from memory.memory_manager import (
    load_memory, update_memory, format_memory_for_prompt,
    should_extract_memory, extract_memory
)

# google.genai / sounddevice take 2-45s to import on some machines. They are
# only needed once the live voice session starts (after the window is shown),
# so they are imported lazily inside the methods that actually use them.

def _genai():
    from google import genai
    return genai


def _types():
    from google.genai import types
    return types

# ---- Lazy action loading -----------------------------------------------
# Action modules pull heavy deps (playwright, pandas, cv2, pyautogui,
# faster-whisper, …). Importing all of them at startup makes the app feel
# slow on every laptop, so a module is imported only the first time the
# model actually calls that tool. Python caches modules, so the first call
# pays the import cost and every later call is free.
_ACTION_MODULES: dict[str, tuple[str, str]] = {
    "open_app":          ("actions.open_app",          "open_app"),
    "weather_action":    ("actions.weather_report",    "weather_action"),
    "browser_control":   ("actions.browser_control",   "browser_control"),
    "file_controller":   ("actions.file_controller",   "file_controller"),
    "send_message":      ("actions.send_message",      "send_message"),
    "reminder":          ("actions.reminder",          "reminder"),
    "youtube_video":     ("actions.youtube_video",     "youtube_video"),
    "file_processor":    ("actions.file_processor",    "file_processor"),
    "screen_process":    ("actions.screen_processor",  "screen_process"),
    "computer_settings": ("actions.computer_settings", "computer_settings"),
    "desktop_control":   ("actions.desktop",           "desktop_control"),
    "code_helper":       ("actions.code_helper",       "code_helper"),
    "dev_agent":         ("actions.dev_agent",         "dev_agent"),
    "coding_agent":      ("actions.coding_agent",      "coding_agent"),
    "web_search_action": ("actions.web_search",        "web_search"),
    "computer_control":  ("actions.computer_control",  "computer_control"),
    "game_updater":      ("actions.game_updater",      "game_updater"),
    "flight_finder":     ("actions.flight_finder",     "flight_finder"),
    "adb_control":       ("actions.adb_control",       "adb_control"),
    "router_control":    ("actions.router_control",    "router_control"),
    "phone_agent":       ("actions.phone_agent",       "phone_agent"),
    "notion_control":    ("actions.notion_control",    "notion_control"),
    "termux_control":    ("actions.termux_control",    "termux_control"),
    "mission_control":   ("actions.mission_control",   "mission_control"),
}


def _action(name: str):
    """Get an action callable, importing its module on first use."""
    mod_path, attr = _ACTION_MODULES[name]
    return getattr(importlib.import_module(mod_path), attr)


def get_base_dir():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent


BASE_DIR        = get_base_dir()
API_CONFIG_PATH = BASE_DIR / "config" / "api_keys.json"
PROMPT_PATH     = BASE_DIR / "core" / "prompt.txt"
LIVE_MODEL          = "models/gemini-2.5-flash-native-audio-preview-12-2025"
CHANNELS            = 1
SEND_SAMPLE_RATE    = 16000
RECEIVE_SAMPLE_RATE = 24000
CHUNK_SIZE          = 1024


class _LiveDataWarningFilter(__import__("logging").Filter):
    """Drops the expected google-genai Live 'non-data parts' noise.

    Native-audio responses mix inline audio (data) with text/thought parts,
    so `response.data` always logs this warning once. It is harmless and
    confuses users ("tv pr yt khol pe ye hota h"), so hide exactly this
    message and keep every other warning.
    """
    def filter(self, record) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        if "non-data parts in the response" in msg:
            return False
        if "non-text parts in the response" in msg:
            return False
        return True


try:
    import logging as _logging
    _logging.getLogger("google_genai.types").addFilter(_LiveDataWarningFilter())
    _logging.getLogger("google.genai.types").addFilter(_LiveDataWarningFilter())
except Exception:
    pass


def _get_api_key() -> str:
    with open(API_CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)["gemini_api_key"]


def _get_voice_name() -> str:
    try:
        with open(API_CONFIG_PATH, "r", encoding="utf-8") as f:
            v = str(json.load(f).get("voice_name", "") or "").strip()
        if v in ("Sulafat", "Kore", "Aoede", "Leda", "Callirrhoe",
                 "Autonoe", "Charon", "Puck", "Fenrir", "Orus", "Enceladus"):
            return v
    except Exception:
        pass
    return "Sulafat"


def _load_system_prompt() -> str:
    try:
        return PROMPT_PATH.read_text(encoding="utf-8")
    except Exception:
        return (
            "You are REYA, Tony Stark's AI assistant. "
            "Be concise, direct, and always use the provided tools to complete tasks. "
            "Never simulate or guess results — always call the appropriate tool."
        )
    
_last_memory_input = ""

def _update_memory_async(user_text: str, momo_text: str) -> None:
    global _last_memory_input

    user_text   = (user_text   or "").strip()
    momo_text = (momo_text or "").strip()

    if len(user_text) < 5 or user_text == _last_memory_input:
        return
    _last_memory_input = user_text

    try:
        api_key = _get_api_key()
        if not should_extract_memory(user_text, momo_text, api_key):
            return
        data = extract_memory(user_text, momo_text, api_key)
        if data:
            update_memory(data)
            print(f"[Memory] ✅ {list(data.keys())}")
    except Exception as e:
        if "429" not in str(e):
            print(f"[Memory] ⚠️ {e}")

TOOL_DECLARATIONS = [
    {
        "name": "open_app",
        "description": (
            "Opens any application on the Windows PC ONLY. "
            "Never use for Android phone / Android TV / Smart TV — those go to adb_control. "
            "Use this whenever the user asks to open, launch, or start any PC app, "
            "website, or program. Always call this tool — never just say you opened it."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "app_name": {
                    "type": "STRING",
                    "description": "Exact name of the application (e.g. 'WhatsApp', 'Chrome', 'Spotify')"
                }
            },
            "required": ["app_name"]
        }
    },
    {
        "name": "web_search",
        "description": "Searches the web for any information.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query":  {"type": "STRING", "description": "Search query"},
                "mode":   {"type": "STRING", "description": "search (default) or compare"},
                "items":  {"type": "ARRAY", "items": {"type": "STRING"}, "description": "Items to compare"},
                "aspect": {"type": "STRING", "description": "price | specs | reviews"}
            },
            "required": ["query"]
        }
    },
    {
        "name": "weather_report",
        "description": "Gives the weather report to user",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "city": {"type": "STRING", "description": "City name"}
            },
            "required": ["city"]
        }
    },
    {
        "name": "send_message",
        "description": "Sends a text message via WhatsApp, Telegram, or other messaging platform.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "receiver":     {"type": "STRING", "description": "Recipient contact name"},
                "message_text": {"type": "STRING", "description": "The message to send"},
                "platform":     {"type": "STRING", "description": "Platform: WhatsApp, Telegram, etc."}
            },
            "required": ["receiver", "message_text", "platform"]
        }
    },
    {
        "name": "reminder",
        "description": "Sets a timed reminder using Windows Task Scheduler.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "date":    {"type": "STRING", "description": "Date in YYYY-MM-DD format"},
                "time":    {"type": "STRING", "description": "Time in HH:MM format (24h)"},
                "message": {"type": "STRING", "description": "Reminder message text"}
            },
            "required": ["date", "time", "message"]
        }
    },
    {
        "name": "youtube_video",
        "description": (
            "Controls YouTube on the Windows PC browser ONLY. "
            "Never use for Android phone / Android TV — those go to adb_control "
            "(e.g. 'tv par youtube khol' = adb_control open_app on Tv). "
            "Use for: playing videos, summarizing a video's content, "
            "getting video info, or showing trending videos."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {"type": "STRING", "description": "play | summarize | get_info | trending (default: play)"},
                "query":  {"type": "STRING", "description": "Search query for play action"},
                "save":   {"type": "BOOLEAN", "description": "Save summary to Notepad (summarize only)"},
                "region": {"type": "STRING", "description": "Country code for trending e.g. TR, US"},
                "url":    {"type": "STRING", "description": "Video URL for get_info action"},
            },
            "required": []
        }
    },
    {
        "name": "screen_process",
        "description": (
            "Captures and analyzes the screen or webcam image. "
            "MUST be called when user asks what is on screen, what you see, "
            "analyze my screen, look at camera, etc. "
            "You have NO visual ability without this tool. "
            "After calling this tool, stay SILENT — the vision module speaks directly."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "angle": {"type": "STRING", "description": "'screen' to capture display, 'camera' for webcam. Default: 'screen'"},
                "text":  {"type": "STRING", "description": "The question or instruction about the captured image"}
            },
            "required": ["text"]
        }
    },
    {
        "name": "computer_settings",
        "description": (
            "Controls the computer: volume, brightness, window management, keyboard shortcuts, "
            "typing text on screen, closing apps, fullscreen, dark mode, WiFi, restart, shutdown, "
            "scrolling, tab management, zoom, screenshots, lock screen, refresh/reload page. "
            "Use for ANY single computer control command. NEVER route to agent_task."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING", "description": "The action to perform"},
                "description": {"type": "STRING", "description": "Natural language description of what to do"},
                "value":       {"type": "STRING", "description": "Optional value: volume level, text to type, etc."}
            },
            "required": []
        }
    },
    {
        "name": "browser_control",
        "description": (
            "Controls the web browser. Use for: opening websites, searching the web, "
            "clicking elements, filling forms, scrolling, any web-based task."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING", "description": "go_to | search | click | type | scroll | fill_form | smart_click | smart_type | get_text | press | close"},
                "url":         {"type": "STRING", "description": "URL for go_to action"},
                "query":       {"type": "STRING", "description": "Search query for search action"},
                "selector":    {"type": "STRING", "description": "CSS selector for click/type"},
                "text":        {"type": "STRING", "description": "Text to click or type"},
                "description": {"type": "STRING", "description": "Element description for smart_click/smart_type"},
                "direction":   {"type": "STRING", "description": "up or down for scroll"},
                "key":         {"type": "STRING", "description": "Key name for press action"},
                "incognito":   {"type": "BOOLEAN", "description": "Open in private/incognito mode"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "file_controller",
        "description": "Manages files and folders: list, create, delete, move, copy, rename, read, write, find, disk usage.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING", "description": "list | create_file | create_folder | delete | move | copy | rename | read | write | find | largest | disk_usage | organize_desktop | info"},
                "path":        {"type": "STRING", "description": "File/folder path or shortcut: desktop, downloads, documents, home"},
                "destination": {"type": "STRING", "description": "Destination path for move/copy"},
                "new_name":    {"type": "STRING", "description": "New name for rename"},
                "content":     {"type": "STRING", "description": "Content for create_file/write"},
                "name":        {"type": "STRING", "description": "File name to search for"},
                "extension":   {"type": "STRING", "description": "File extension to search (e.g. .pdf)"},
                "count":       {"type": "INTEGER", "description": "Number of results for largest"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "desktop_control",
        "description": "Controls the desktop: wallpaper, organize, clean, list, stats.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {"type": "STRING", "description": "wallpaper | wallpaper_url | organize | clean | list | stats | task"},
                "path":   {"type": "STRING", "description": "Image path for wallpaper"},
                "url":    {"type": "STRING", "description": "Image URL for wallpaper_url"},
                "mode":   {"type": "STRING", "description": "by_type or by_date for organize"},
                "task":   {"type": "STRING", "description": "Natural language desktop task"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "code_helper",
        "description": "Writes, edits, explains, runs, or builds code files.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING", "description": "write | edit | explain | run | build | auto (default: auto)"},
                "description": {"type": "STRING", "description": "What the code should do or what change to make"},
                "language":    {"type": "STRING", "description": "Programming language (default: python)"},
                "output_path": {"type": "STRING", "description": "Where to save the file"},
                "file_path":   {"type": "STRING", "description": "Path to existing file for edit/explain/run/build"},
                "code":        {"type": "STRING", "description": "Raw code string for explain"},
                "args":        {"type": "STRING", "description": "CLI arguments for run/build"},
                "timeout":     {"type": "INTEGER", "description": "Execution timeout in seconds (default: 30)"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "dev_agent",
        "description": "Builds complete multi-file projects from scratch: plans, writes files, installs deps, opens VSCode, runs and fixes errors. BACKGROUND TOOL: returns instantly, runs in parallel while you keep talking. The result arrives automatically as a background update — then announce it briefly.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "description":  {"type": "STRING", "description": "What the project should do"},
                "language":     {"type": "STRING", "description": "Programming language (default: python)"},
                "project_name": {"type": "STRING", "description": "Optional project folder name"},
                "timeout":      {"type": "INTEGER", "description": "Run timeout in seconds (default: 30)"},
            },
            "required": ["description"]
        }
    },
    {
        "name": "coding_agent",
        "description": "In-build lightweight coding agent (mini-SWE style, bash-only). Builds/fixes multi-file projects using its OWN separate OpenAI-compatible API key (Settings > CODING AGENT). Use for: website banana, code project banana, errors fix karna. BACKGROUND TOOL: returns instantly, runs in parallel while you keep talking. The result arrives automatically as a background update — then announce it briefly. Prefer this over dev_agent for coding.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "description":  {"type": "STRING", "description": "What the project should do"},
                "language":     {"type": "STRING", "description": "Programming language (default: python)"},
                "project_name": {"type": "STRING", "description": "Optional project folder name"},
                "max_steps":    {"type": "INTEGER", "description": "Max bash steps (default: 25, max: 50)"},
                "timeout":      {"type": "INTEGER", "description": "Per-command timeout in seconds (default: 30)"},
            },
            "required": ["description"]
        }
    },
    {
        "name": "agent_task",
        "description": (
            "Executes complex multi-step tasks requiring multiple different tools. "
            "Examples: 'research X and save to file', 'find and organize files'. "
            "DO NOT use for single commands. NEVER use for Steam/Epic — use game_updater. "
            "BACKGROUND TOOL: returns instantly, runs in parallel while you keep talking. "
            "Never say 'wait' — the result arrives automatically as a background update, "
            "then announce it briefly."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "goal":     {"type": "STRING", "description": "Complete description of what to accomplish"},
                "priority": {"type": "STRING", "description": "low | normal | high (default: normal)"}
            },
            "required": ["goal"]
        }
    },
    {
        "name": "computer_control",
        "description": "Direct computer control: type, click, hotkeys, scroll, move mouse, screenshots, find elements on screen.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING", "description": "type | smart_type | click | double_click | right_click | hotkey | press | scroll | move | copy | paste | screenshot | wait | clear_field | focus_window | screen_find | screen_click | random_data | user_data"},
                "text":        {"type": "STRING", "description": "Text to type or paste"},
                "x":           {"type": "INTEGER", "description": "X coordinate"},
                "y":           {"type": "INTEGER", "description": "Y coordinate"},
                "keys":        {"type": "STRING", "description": "Key combination e.g. 'ctrl+c'"},
                "key":         {"type": "STRING", "description": "Single key e.g. 'enter'"},
                "direction":   {"type": "STRING", "description": "up | down | left | right"},
                "amount":      {"type": "INTEGER", "description": "Scroll amount (default: 3)"},
                "seconds":     {"type": "NUMBER",  "description": "Seconds to wait"},
                "title":       {"type": "STRING",  "description": "Window title for focus_window"},
                "description": {"type": "STRING",  "description": "Element description for screen_find/screen_click"},
                "type":        {"type": "STRING",  "description": "Data type for random_data"},
                "field":       {"type": "STRING",  "description": "Field for user_data: name|email|city"},
                "clear_first": {"type": "BOOLEAN", "description": "Clear field before typing (default: true)"},
                "path":        {"type": "STRING",  "description": "Save path for screenshot"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "game_updater",
        "description": (
            "THE ONLY tool for ANY Steam or Epic Games request. "
            "Use for: installing, downloading, updating games, listing installed games, "
            "checking download status, scheduling updates. "
            "ALWAYS call directly for any Steam/Epic/game request. "
            "NEVER use agent_task, browser_control, or web_search for Steam/Epic."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":    {"type": "STRING",  "description": "update | install | list | download_status | schedule | cancel_schedule | schedule_status (default: update)"},
                "platform":  {"type": "STRING",  "description": "steam | epic | both (default: both)"},
                "game_name": {"type": "STRING",  "description": "Game name (partial match supported)"},
                "app_id":    {"type": "STRING",  "description": "Steam AppID for install (optional)"},
                "hour":      {"type": "INTEGER", "description": "Hour for scheduled update 0-23 (default: 3)"},
                "minute":    {"type": "INTEGER", "description": "Minute for scheduled update 0-59 (default: 0)"},
                "shutdown_when_done": {"type": "BOOLEAN", "description": "Shut down PC when download finishes"},
            },
            "required": []
        }
    },
    {
        "name": "flight_finder",
        "description": "Searches Google Flights and speaks the best options.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "origin":      {"type": "STRING",  "description": "Departure city or airport code"},
                "destination": {"type": "STRING",  "description": "Arrival city or airport code"},
                "date":        {"type": "STRING",  "description": "Departure date (any format)"},
                "return_date": {"type": "STRING",  "description": "Return date for round trips"},
                "passengers":  {"type": "INTEGER", "description": "Number of passengers (default: 1)"},
                "cabin":       {"type": "STRING",  "description": "economy | premium | business | first"},
                "save":        {"type": "BOOLEAN", "description": "Save results to Notepad"},
            },
            "required": ["origin", "destination", "date"]
        }
    },
    {
    "name": "file_processor",
    "description": (
        "Processes any file that the user has uploaded or dropped onto the interface. "
        "Use this when the user refers to an uploaded file and wants an action on it. "
        "Supports: images (describe/ocr/resize/compress/convert), "
        "PDFs (summarize/extract_text/to_word), "
        "Word docs & text files (summarize/fix/reformat/translate), "
        "CSV/Excel (analyze/stats/filter/sort/convert), "
        "JSON/XML (validate/format/analyze), "
        "code files (explain/review/fix/optimize/run/document/test), "
        "audio (transcribe/trim/convert/info), "
        "video (trim/extract_audio/extract_frame/compress/transcribe/info), "
        "archives (list/extract), "
        "presentations (summarize/extract_text). "
        "ALWAYS call this tool when a file has been uploaded and the user gives a command about it. "
        "If the user's command is ambiguous, pick the most logical action for that file type."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "file_path": {
                "type": "STRING",
                "description": "Full path to the uploaded file. Leave empty to use the currently uploaded file."
            },
            "action": {
                "type": "STRING",
                "description": (
                    "What to do with the file. Examples by type:\n"
                    "image: describe | ocr | resize | compress | convert | info\n"
                    "pdf: summarize | extract_text | to_word | info\n"
                    "docx/txt: summarize | fix | reformat | translate_hint | word_count | to_bullet\n"
                    "csv/excel: analyze | stats | filter | sort | convert | info\n"
                    "json: validate | format | analyze | to_csv\n"
                    "code: explain | review | fix | optimize | run | document | test\n"
                    "audio: transcribe | trim | convert | info\n"
                    "video: trim | extract_audio | extract_frame | compress | transcribe | info | convert\n"
                    "archive: list | extract\n"
                    "pptx: summarize | extract_text | analyze"
                )
            },
            "instruction": {
                "type": "STRING",
                "description": "Free-form instruction if action doesn't cover it. E.g. 'translate this to Turkish', 'find all email addresses'"
            },
            "format": {
                "type": "STRING",
                "description": "Target format for conversion. E.g. 'mp3', 'pdf', 'csv', 'png'"
            },
            "width":     {"type": "INTEGER", "description": "Target width for image resize"},
            "height":    {"type": "INTEGER", "description": "Target height for image resize"},
            "scale":     {"type": "NUMBER",  "description": "Scale factor for image resize (e.g. 0.5)"},
            "quality":   {"type": "INTEGER", "description": "Quality 1-100 for image/video compress"},
            "start":     {"type": "STRING",  "description": "Start time for trim: seconds or HH:MM:SS"},
            "end":       {"type": "STRING",  "description": "End time for trim: seconds or HH:MM:SS"},
            "timestamp": {"type": "STRING",  "description": "Timestamp for video frame extraction HH:MM:SS"},
            "column":    {"type": "STRING",  "description": "Column name for CSV filter/sort"},
            "value":     {"type": "STRING",  "description": "Filter value for CSV filter"},
            "condition": {"type": "STRING",  "description": "Filter condition: equals|contains|gt|lt"},
            "ascending": {"type": "BOOLEAN", "description": "Sort order for CSV sort (default: true)"},
            "save":      {"type": "BOOLEAN", "description": "Save result to file (default: true)"},
            "destination": {"type": "STRING", "description": "Output folder for archive extract"},
        },
        "required": []
    }
},
    {
        "name": "adb_control",
        "description": (
            "THE ONLY tool for Android phones/tablets AND Android TV / Smart TV via ADB. "
            "Use when user names a saved device (nickname e.g. 'Tv'), gives an IP, or says "
            "'phone pe / mobile me / tv par / tv pe / dusre device me ye kar'. "
            "TV (Mi TV / Android TV / Smart TV) is handled HERE, not by phone_agent, "
            "not by youtube_video, not by open_app. "
            "BUT: default phone ka lock / unlock / app open / app close / sms / volume / "
            "torch / info kabhi yahan se NAHI — wo termux_control (Companion system) se. "
            "Yahan sirf: TV, named devices, tap/swipe/type, screenshots, app_list, "
            "shell, connect/pair/list, wifi-bluetooth toggle, clear_recents, endcall. "
            "Examples: 'tv par youtube khol' = open_app + device 'Tv' + app 'youtube'; "
            "'phone me youtube khol' = device empty (default) + app 'youtube'. "
            "If user names TV/television/smart TV, ALWAYS set device to the saved TV "
            "nickname — never leave it empty. "
            "Handles: connect, pair, list, scan (auto-find phones on WiFi, no IP needed), tap, swipe, type, key press, open_app/close_app by NAME (package auto-found, TV leanback supported), app_list, "
            "open_url, shell, screenshot, info, rename, set_default, disconnect, "
            "call (needs number), endcall, sms (needs number+text), clear_recents, torch, "
            "wifi/bluetooth (needs state on/off), volume (needs direction up/down/mute + steps), "
            "brightness (needs level 0-100), lock, unlock (saved phone_password auto-used from memory, no need to ask), notifications. "
            "In-app multi-step kaam (WhatsApp call, Insta DM) phone_agent se; "
            "ye seedhe ADB wale kaam isi se. "
            "Devices auto-save with names so IPs are never repeated. "
            "Installed apps auto-index on connect — open/close by spoken name, "
            "no package needed (scan_apps forces a fresh app scan). "
            "Unlock ke liye password mat mango — memory wala auto lagta hai. "
            "VERB MAP (Hindi/English, exact action chuno): khol/kholo/open/launch/chalao → open_app; "
            "band/close/hatayo → close_app; list/dikhao/saare apps → app_list. "
            "open_app/close_app ko DIRECT bulao — package dhoondhne ke liye app_list PEHLE kabhi mat bulao "
            "(naam se direct khulta/band hota hai, package auto-resolve hota hai). "
            "app_list sirf tab jab user EXPLICITLY list mange; uska result DATA hai — "
            "kabhi zor se mat padho, 1-line summary do (e.g. '431 apps hain, Insta/YT sab installed hai'). "
            "open_app/close_app ke baad result verify hota hai, isliye tool ka jawab hi bolo. "
            "If 'device' is empty, the default/only saved device is used. "
            "'phone me youtube khol' means device empty (default) + app 'youtube'. "
            "'app' me SIRF app ka naam likho (youtube, instagram) — "
            "khol/kholo/open jaisa verb kabhi mat jodo."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":   {"type": "STRING", "description": "connect | pair | disconnect | list | scan | scan_apps | set_default | rename | tap | swipe | type | key | open_app | close_app | app_list | open_url | shell | screenshot | info | lock | unlock | call | endcall | end_call | sms | clear_recents | torch | wifi | bluetooth | volume | brightness | notifications"},
                "device":   {"type": "STRING", "description": "Saved nickname, auto-name, IP or IP:port. Empty = default device."},
                "ip":       {"type": "STRING", "description": "Device IP for connect/pair (USB-TV mode me sirf IP, port auto 5555)"},
                "mode":     {"type": "STRING", "description": "wifi (default, pairing supported) | usb (TV/USB-debugging: direct IP:5555, no pairing)"},
                "port":     {"type": "STRING", "description": "Port, default 5555 (pairing port differs)"},
                "code":     {"type": "STRING", "description": "6-digit WiFi pairing code — if given with connect, pair is done automatically first"},
                "password": {"type": "STRING", "description": "Screen-lock PIN/password for unlock (optional — memory wala auto-used hota hai)"},
                "pin":      {"type": "STRING", "description": "Alias for password (unlock only)"},
                "nickname": {"type": "STRING", "description": "Nickname to save, e.g. mummy_phone"},
                "new_name": {"type": "STRING", "description": "New nickname for rename action"},
                "all":      {"type": "BOOLEAN", "description": "Disconnect all (disconnect only)"},
                "x":        {"type": "INTEGER", "description": "X for tap"},
                "y":        {"type": "INTEGER", "description": "Y for tap"},
                "x1":       {"type": "INTEGER", "description": "Swipe start X"},
                "y1":       {"type": "INTEGER", "description": "Swipe start Y"},
                "x2":       {"type": "INTEGER", "description": "Swipe end X"},
                "y2":       {"type": "INTEGER", "description": "Swipe end Y"},
                "duration_ms": {"type": "INTEGER", "description": "Swipe duration ms (default 300)"},
                "text":     {"type": "STRING", "description": "Text to type on device (type/sms)"},
                "key":      {"type": "STRING", "description": "home | back | enter | volume_up | volume_down | power ..."},
                "package":  {"type": "STRING", "description": "Android package for open_app/close_app, e.g. com.youtube.android (optional if app given)"},
                "app":      {"type": "STRING", "description": "App name for open_app/close_app/app_list filter — package auto-found, e.g. YouTube"},
                "url":      {"type": "STRING", "description": "URL for open_url action"},
                "command":  {"type": "STRING", "description": "Raw shell command for shell action"},
                "number":   {"type": "STRING", "description": "Phone number for call/sms actions"},
                "state":    {"type": "STRING", "description": "on/off for wifi/bluetooth/torch/notifications"},
                "direction": {"type": "STRING", "description": "up/down/mute for volume action"},
                "steps":    {"type": "INTEGER", "description": "Key-press count for volume (default 3)"},
                "level":    {"type": "INTEGER", "description": "0-100 for brightness action"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "router_control",
        "description": (
            "THE ONLY tool for home WiFi router control (Airtel Sercomm ONT). "
            "Use when user says WiFi/net band/on for a person or device, "
            "asks kaun WiFi pe juda hai, or wants a device blocked/unblocked. "
            "Examples: 'chotu ke phone ka net band kar' = block + device 'chotu ka phone'; "
            "'uska wifi on kar de' = unblock; 'kaun kaun juda hai' = list. "
            "Handles: list, block, unblock, status. "
            "Device can be nickname (remembered), hostname, IP or MAC — "
            "first time MAC/hostname do, phir naam hi kaafi. "
            "Speed limit / daily quota is NOT supported by the router — "
            "agar user mange to seedha bolo ye router pe possible nahi, "
            "block/unblock ya time rule hi ho sakta hai. "
            "Block/unblock me router 10-40 sec leta hai — tool turant bulao, "
            "result ka wait mat karo, result khud announce hoga."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {"type": "STRING", "description": "list | block | unblock | status"},
                "device": {"type": "STRING", "description": "Nickname, hostname, IP or MAC of the device"},
                "target": {"type": "STRING", "description": "Alias for device"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "notion_control",
        "description": (
            "THE ONLY tool for Notion — second brain: yaad rakhna, bhoolna, "
            "tasks, notes. Use when user says 'notion me', 'yaad rakh', "
            "'task add kar', 'mere tasks bata', 'note save kar', 'diary likh'. "
            "Memory/tasks/notes Notion databases me rehte hain, laptop pe nahi."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {"type": "STRING", "description": "remember | forget | recall | add_task | list_tasks | done_task | save_note | search | journal | status"},
                "category": {"type": "STRING", "description": "identity | preferences | projects | relationships | wishes | notes (remember only)"},
                "key": {"type": "STRING", "description": "Short snake_case key (remember/forget)"},
                "value": {"type": "STRING", "description": "Fact to remember (remember only)"},
                "query": {"type": "STRING", "description": "Search text (recall/search)"},
                "title": {"type": "STRING", "description": "Task/note title (add_task/done_task/save_note)"},
                "content": {"type": "STRING", "description": "Note content (save_note only)"},
                "tags": {"type": "STRING", "description": "Space-separated tags (save_note only)"},
                "due": {"type": "STRING", "description": "Due date YYYY-MM-DD (add_task only)"},
                "priority": {"type": "STRING", "description": "low | normal | high (add_task only)"},
                "status": {"type": "STRING", "description": "Todo | Doing | Done filter (list_tasks only)"},
                "text": {"type": "STRING", "description": "Journal entry text (journal only)"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "termux_control",
        "description": (
            "THE ONLY tool for phone-over-MQTT — kahin se bhi, bina ADB/WiFi ke. "
            "DEFAULT PHONE ka lock / unlock / app open (app_open) / app close "
            "(app_close) SIRF yahan se — adb_control se kabhi nahi. "
            "Use when user says 'termux se', 'phone ki battery/location/OTP bata', "
            "'sms bhej/padh', 'photo kheench/lao', 'phone se bulwa', "
            "ya phone se file lao. Pehli baar action=pair (phone jodne ke liye). "
            "UI-tap wale kaam (Insta DM, ticket) iske NAHI — wo adb/phone_agent se. "
            "ROUTING (galti mat karna): 'recent apps clear/saaf/band karo' = clear_recents "
            "(KABHI recent nahi); 'phone me kya hua/khabar' = recent (event feed)."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {"type": "STRING", "description": "pair | status | recent | open | media | info | volume | brightness | exec | sms_list | sms_send | read_otp | call_log | location | battery | photo | photo_pull | notifications | speak | torch | vibrate | clipboard_get | clipboard_set | wifi_info | contacts | file_pull | file_push | provision | app_open | app_close | clear_recents | app_list | app_list_sync | app_alias | lock | unlock | ui | uscreen"},
                "device": {"type": "STRING", "description": "Termux host nickname/IP. Empty = default host."},
                "command": {"type": "STRING", "description": "Shell command (exec only)"},
                "number": {"type": "STRING", "description": "Phone number (sms_send only)"},
                "text": {"type": "STRING", "description": "Message/text (sms_send/speak/clipboard_set)"},
                "limit": {"type": "STRING", "description": "How many rows (sms_list/call_log)"},
                "camera": {"type": "STRING", "description": "Camera id, 0=back 1=front (photo)"},
                "path": {"type": "STRING", "description": "Local save path (photo_pull)"},
                "query": {"type": "STRING", "description": "Name filter (contacts)"},
                "state": {"type": "STRING", "description": "on/off (torch)"},
                "remote": {"type": "STRING", "description": "Phone path (file_pull/file_push)"},
                "local": {"type": "STRING", "description": "PC path (file_pull/file_push)"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "mission_control",
        "description": (
            "Mission Mode — bahar recording + vapsi pe Notion. "
            "'mission start/stop/status' jaldi hote hain. "
            "'mission lao/pull' lamba kaam hai (kheench + transcribe + Notion). "
            "'mission debrief/list' aakhri khaas baatein / hisaab."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {"type": "STRING", "description": "start | stop | status | pull | debrief | list"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "shutdown_momo",
    "description": (
        "Shuts down the assistant completely. "
        "Call this when the user expresses intent to end the conversation, "
        "close the assistant, say goodbye, or stop Momo. "
        "The user can say this in ANY language."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {},
    }
    },
    {
        "name": "save_memory",
        "description": (
            "Save an important personal fact about the user to long-term memory. "
            "Call this silently whenever the user reveals something worth remembering: "
            "name, age, city, job, preferences, hobbies, relationships, projects, or future plans. "
            "Do NOT call for: weather, reminders, searches, or one-time commands. "
            "Do NOT announce that you are saving — just call it silently. "
            "Values must be in English regardless of the conversation language."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "category": {
                    "type": "STRING",
                    "description": (
                        "identity — name, age, birthday, city, job, language, nationality | "
                        "preferences — favorite food/color/music/film/game/sport, hobbies | "
                        "projects — active projects, goals, things being built | "
                        "relationships — friends, family, partner, colleagues | "
                        "wishes — future plans, things to buy, travel dreams | "
                        "notes — habits, schedule, anything else worth remembering"
                    )
                },
                "key":   {"type": "STRING", "description": "Short snake_case key (e.g. name, favorite_food, sister_name)"},
                "value": {"type": "STRING", "description": "Concise value in English (e.g. Fatih, pizza, older sister)"},
            },
            "required": ["category", "key", "value"]
        }
    },
    {
        "name": "phone_agent",
        "description": (
            "THE tool for DOING things INSIDE phone apps — WhatsApp call/message, "
            "Instagram DM, YouTube search/play, ticket book karna, etc. "
            "Phone ONLY — never for Android TV / Smart TV (TV goes to adb_control). "
            "Seedhe phone wale kaam (sms/torch/volume/lock/unlock/app-open) termux_control se. "
            "YouTube search/play, song pause/next, link-open turant (1-step, no wait) hote hain. "
            "Seedha goal bolo, ye phone ki screen dekh ke khud tap/type karta hai. "
            "Default phone pe Companion se (bina ADB/WiFi), TV/dusre device pe "
            "ADB se (uske liye wireless debugging ON chahiye, warna fail hoga). "
            "Sirf app kholna/band karna ho to KABHI ye tool mat bulao — "
            "termux_control (app_open/app_close) use karo. "
            "'phone me X' me device khaali chhodo (default). "
            "'goal' me saaf kaam likho, verb mat kaato "
            "(e.g. 'mummy ko WhatsApp pe call karo'). "
            "BACKGROUND TOOL: returns instantly, runs in parallel while you keep talking. "
            "The result arrives automatically as a background update — then announce it briefly."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "goal":      {"type": "STRING", "description": "What to do on the phone, plain words"},
                "device":    {"type": "STRING", "description": "Saved nickname/IP. Empty = default device."},
                "max_steps": {"type": "INTEGER", "description": "Max tap/type steps (default 12, max 20)"},
            },
            "required": ["goal"]
        }
    },
    {
        "name": "pair_qr",
        "description": (
            "Shows a pairing QR for the REYA Companion phone app — the ONLY way "
            "to connect/reconnect a phone. Call this when user says 'QR dikha', "
            "'phone pair kar', 'phone connect kar', 'pairing code', ya phone "
            "jud nahi raha ho. QR PERSISTENT hai (purani pairing invalidate NAHI "
            "hoti) — user phone me REYA app khol ke 'QR scan karke pair karo' "
            "button se scan karega, agent khud ON ho jayega. Optional nickname "
            "deke (e.g. 'mummy', 'mera_phone') us naam ka alag device QR banao "
            "taaki specific phone pe kaam ho sake. Hamesha call karo, "
            "kabhi code/secret khud mat banao ya zor se mat padho."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "nickname": {"type": "STRING", "description": "Optional device nickname, e.g. mummy_phone. Empty = default device."},
            },
        }
    },
]


_CTRL_TOKEN_RE = re.compile(r"<ctrl\d+>", re.IGNORECASE)


def _clean_transcription(text: str) -> str:
    """Gemini native-audio transcriptions leak internal control tokens
    (e.g. '<ctrl46>') when the model emits no real speech. Strip them (plus
    other stray control chars) so logs/memory never fill with garbage and
    empty turns are correctly seen as empty (silent)."""
    if not text:
        return ""
    t = _CTRL_TOKEN_RE.sub("", text)
    t = "".join(ch for ch in t if ch == "\n" or ch == "\t" or ord(ch) >= 32)
    return re.sub(r"[ \t]+", " ", t).strip()


class _ReconnectRequested(Exception):
    """Raised inside the live TaskGroup to force an instant reconnect
    (e.g. user switched voice in Settings — no app restart needed)."""
    pass


class MomoLive:

    def __init__(self, ui: MomoUI):
        self.ui             = ui
        self.session        = None
        self.audio_in_queue = None
        self.out_queue      = None
        self._loop          = None
        self._is_speaking   = False
        self._speaking_lock = threading.Lock()
        self._last_turn_ts  = 0.0
        self._reconnect_event = threading.Event()
        self._pending_voice: str | None = None
        self.ui.on_text_command = self._on_text_command
        try:
            self.ui.on_voice_changed = self.request_voice_change
        except Exception:
            pass

    def request_voice_change(self, voice: str | None = None):
        """Called from UI thread the moment the voice dropdown changes.

        Sirf flag set hota hai — live loop khud turant reconnect karke
        nayi voice ke saath wapas connect ho jata hai. Restart nahi chahiye.
        """
        try:
            if voice:
                self._pending_voice = str(voice).strip() or None
        except Exception:
            pass
        self._reconnect_event.set()

    def request_reconnect(self, voice: str | None = None):
        self.request_voice_change(voice)

    async def _watch_reconnect(self):
        """TaskGroup ke andar chalta hai — voice change hote hi reconnect trigger."""
        while True:
            await asyncio.sleep(0.4)
            if self._reconnect_event.is_set():
                self._reconnect_event.clear()
                raise _ReconnectRequested()

    def is_speaking(self) -> bool:
        with self._speaking_lock:
            return self._is_speaking

    def queued_speak(self, text: str):
        """Speak-callback for BACKGROUND agents: never interrupt live speech,
        just queue — the notify pump announces it when the model goes quiet."""
        text = (text or "").strip()
        if not text:
            return
        try:
            get_notify_center().push("progress", text)
            self.ui.write_log(f"[bg-progress] {text[:70]}")
        except Exception:
            pass

    def _on_text_command(self, text: str):
        if not self._loop or not self.session:
            return
        asyncio.run_coroutine_threadsafe(
            self.session.send_client_content(
                turns={"parts": [{"text": text}]},
                turn_complete=True
            ),
            self._loop
        )

    def set_speaking(self, value: bool):
        with self._speaking_lock:
            self._is_speaking = value
        if value:
            self.ui.set_state("SPEAKING")
        elif not self.ui.muted:
            self.ui.set_state("LISTENING")

    def speak(self, text: str):
        if not self._loop or not self.session:
            return
        asyncio.run_coroutine_threadsafe(
            self.session.send_client_content(
                turns={"parts": [{"text": text}]},
                turn_complete=True
            ),
            self._loop
        )

    def speak_error(self, tool_name: str, error: str):
        short = str(error)[:120]
        self.ui.write_log(f"ERR: {tool_name} — {short}")
        self.speak(f"Sir, {tool_name} encountered an error. {short}")

    async def _notify_pump(self):
        """Webhook delivery: background agents push results into the notify
        queue; this pump injects them into the live session — but ONLY when
        the model is quiet (not speaking + 2s since last turn activity), so
        speech is never cut off. The message itself tells the model to
        announce it, so it speaks automatically right after finishing."""
        print("[MOMO] 🔔 Notify pump started")
        center = get_notify_center()
        try:
            while True:
                await asyncio.sleep(0.5)
                if not self.session:
                    continue
                item = center.peek()
                if not item:
                    continue
                if self.is_speaking():
                    continue
                if time.time() - self._last_turn_ts < 2.0:
                    continue
                center.pop()
                try:
                    await self.session.send_client_content(
                        turns={"parts": [{"text": format_notification(
                            item["title"], item["body"])}]},
                        turn_complete=True
                    )
                    self.ui.write_log(f"[bg-announce] {item['title']}")
                    print(f"[MOMO] 🔔 announced: {item['title']}")
                except Exception as e:
                    print(f"[MOMO] ⚠️ notify send failed: {e}")
                    center.requeue_front(item)
        except Exception as e:
            print(f"[MOMO] ❌ Notify pump: {e}")
            raise

    def _build_config(self):
        from datetime import datetime
        types = _types()

        memory     = load_memory()
        mem_str    = format_memory_for_prompt(memory)
        sys_prompt = _load_system_prompt()

        now      = datetime.now()
        time_str = now.strftime("%A, %B %d, %Y — %I:%M %p")
        time_ctx = (
            f"[CURRENT DATE & TIME]\n"
            f"Right now it is: {time_str}\n"
            f"Use this to calculate exact times for reminders.\n\n"
        )

        parts = [time_ctx]
        if mem_str:
            parts.append(mem_str)
        parts.append(sys_prompt)

        # include_thoughts=False: native-audio model ke 'thought' parts
        # `response.data` warning ('non-data parts: text/thought') ka main
        # source hain. Soch band karne se audio+tool-call flow clean rehta hai.
        # Purane SDK/model pe field na ho to silently skip.
        _thinking = None
        try:
            _thinking = types.ThinkingConfig(include_thoughts=False)
        except Exception:
            _thinking = None

        _cfg_kwargs = dict(
            response_modalities=["AUDIO"],
            output_audio_transcription={},
            input_audio_transcription={},
            system_instruction="\n".join(parts),
            tools=[{"function_declarations": TOOL_DECLARATIONS}],
            session_resumption=types.SessionResumptionConfig(),
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(
                        voice_name=_get_voice_name()
                    )
                )
            ),
        )
        if _thinking is not None:
            _cfg_kwargs["thinking_config"] = _thinking
        return types.LiveConnectConfig(**_cfg_kwargs)

    async def _execute_tool(self, fc) -> "types.FunctionResponse":
        types = _types()
        name = fc.name
        args = dict(fc.args or {})

        print(f"[MOMO] 🔧 {name}  {args}")
        self.ui.set_state("THINKING")
        if name == "save_memory":
            category = args.get("category", "notes")
            key      = args.get("key", "")
            value    = args.get("value", "")
            if key and value:
                update_memory({category: {key: {"value": value}}})
                print(f"[Memory] 💾 save_memory: {category}/{key} = {value}")
            if not self.ui.muted:
                self.ui.set_state("LISTENING")
            return types.FunctionResponse(
                id=fc.id, name=name,
                response={"result": "ok", "silent": True}
            )

        loop   = asyncio.get_event_loop()
        result = "Done."

        try:
            if name == "open_app":
                r = await loop.run_in_executor(None, lambda: _action("open_app")(parameters=args, response=None, player=self.ui))
                result = r or f"Opened {args.get('app_name')}."

            elif name == "weather_report":
                r = await loop.run_in_executor(None, lambda: _action("weather_action")(parameters=args, player=self.ui))
                result = r or "Weather delivered."

            elif name == "browser_control":
                r = await loop.run_in_executor(None, lambda: _action("browser_control")(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "file_controller":
                r = await loop.run_in_executor(None, lambda: _action("file_controller")(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "send_message":
                r = await loop.run_in_executor(None, lambda: _action("send_message")(parameters=args, response=None, player=self.ui, session_memory=None))
                result = r or f"Message sent to {args.get('receiver')}."

            elif name == "reminder":
                r = await loop.run_in_executor(None, lambda: _action("reminder")(parameters=args, response=None, player=self.ui))
                result = r or "Reminder set."

            elif name == "youtube_video":
                r = await loop.run_in_executor(None, lambda: _action("youtube_video")(parameters=args, response=None, player=self.ui))
                result = r or "Done."
            elif name == "file_processor":
                if not args.get("file_path") and self.ui.current_file:
                    args["file_path"] = self.ui.current_file
                r = await loop.run_in_executor(
                    None,
                    lambda: _action("file_processor")(parameters=args, player=self.ui, speak=self.speak)
                )
                result = r or "Done."


            elif name == "screen_process":
                threading.Thread(
                    target=_action("screen_process"),
                    kwargs={"parameters": args, "response": None,
                            "player": self.ui, "session_memory": None},
                    daemon=True
                ).start()
                result = "Vision module activated. Stay completely silent — vision module will speak directly."

            elif name == "computer_settings":
                r = await loop.run_in_executor(None, lambda: _action("computer_settings")(parameters=args, response=None, player=self.ui))
                result = r or "Done."

            elif name == "desktop_control":
                r = await loop.run_in_executor(None, lambda: _action("desktop_control")(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "code_helper":
                r = await loop.run_in_executor(None, lambda: _action("code_helper")(parameters=args, player=self.ui, speak=self.speak))
                result = r or "Done."

            elif name == "dev_agent":
                goal = args.get("description", "")
                self.ui.write_log(f"[bg-start] dev_agent: {goal[:70]}")
                run_background(
                    "dev_agent", goal,
                    lambda: _action("dev_agent")(parameters=args, player=self.ui, speak=self.queued_speak),
                    log=self.ui.write_log,
                )
                result = (f"Dev-agent started in background for: {goal}. "
                          "Keep talking — no waiting. The result will arrive automatically "
                          "as a background update when done, then announce it.")

            elif name == "coding_agent":
                goal = args.get("description", "")
                self.ui.write_log(f"[bg-start] coding_agent: {goal[:70]}")
                run_background(
                    "coding_agent", goal,
                    lambda: _action("coding_agent")(parameters=args, player=self.ui, speak=self.queued_speak),
                    log=self.ui.write_log,
                )
                result = (f"Coding-agent started in background for: {goal}. "
                          "Keep talking — no waiting. The result will arrive automatically "
                          "as a background update when done, then announce it.")

            elif name == "agent_task":
                from agent.task_queue import get_queue, TaskPriority
                priority_map = {"low": TaskPriority.LOW, "normal": TaskPriority.NORMAL, "high": TaskPriority.HIGH}
                priority = priority_map.get(args.get("priority", "normal").lower(), TaskPriority.NORMAL)
                goal = args.get("goal", "")
                center = get_notify_center()
                self.ui.write_log(f"[bg-start] agent_task: {goal[:70]}")
                task_id = get_queue().submit(
                    goal=goal, priority=priority, speak=self.queued_speak,
                    on_complete=lambda tid, res, g=goal: (
                        center.push("agent_task", f"{g} → {res}"),
                        self.ui.write_log(f"[bg] task {tid} done.")),
                    on_error=lambda tid, err, g=goal: (
                        center.push("agent_task", f"{g} → failed: {err}"),
                        self.ui.write_log(f"[bg] task {tid} failed.")),
                )
                result = (f"Task started in background (ID: {task_id}). "
                          "Keep talking — no waiting. The result will arrive automatically "
                          "as a background update when done, then announce it.")

            elif name == "web_search":
                r = await loop.run_in_executor(None, lambda: _action("web_search_action")(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "computer_control":
                r = await loop.run_in_executor(None, lambda: _action("computer_control")(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "game_updater":
                r = await loop.run_in_executor(None, lambda: _action("game_updater")(parameters=args, player=self.ui, speak=self.speak))
                result = r or "Done."

            elif name == "flight_finder":
                r = await loop.run_in_executor(None, lambda: _action("flight_finder")(parameters=args, player=self.ui))
                result = r or "Done."
            elif name == "adb_control":
                if not args.get("device"):
                    try:
                        sel = self.ui.selected_adb_device
                        if sel:
                            args["device"] = sel
                    except Exception:
                        pass
                # TAALA: default-phone lock/unlock/open/close hamesha Companion
                # system se — model ne adb_control bhi bheja to yahi pakad lega.
                # (TV/unknown-app wapas ADB pe girte hain, router wahi batata hai.)
                _act0 = str((args or {}).get("action", "") or "").strip().lower()
                _routed = False
                if _act0 in ("open_app", "close_app", "lock", "unlock"):
                    try:
                        from core.phone_router import try_termux_first
                        _h, _r = await loop.run_in_executor(
                            None, lambda: try_termux_first(_act0, dict(args or {})))
                        if _h or _r:
                            result = _r or "Done."
                            _routed = True
                    except Exception as _e:
                        print(f"[MOMO] router-taala miss: {_e}")
                if not _routed:
                    r = await loop.run_in_executor(None, lambda: _action("adb_control")(parameters=args, player=self.ui))
                    result = r or "Done."
            elif name == "router_control":
                r = await loop.run_in_executor(None, lambda: _action("router_control")(parameters=args, player=self.ui))
                result = r or "Done."
            elif name == "phone_agent":
                if not args.get("device"):
                    try:
                        sel = self.ui.selected_adb_device
                        if sel:
                            args["device"] = sel
                    except Exception:
                        pass
                goal = args.get("goal", "")
                self.ui.write_log(f"[bg-start] phone_agent: {goal[:70]}")
                run_background(
                    "phone_agent", goal,
                    lambda: _action("phone_agent")(parameters=args, player=self.ui),
                    log=self.ui.write_log,
                )
                result = (f"Phone-agent started in background for: {goal}. "
                          "Keep talking — no waiting. The result will arrive automatically "
                          "as a background update when done, then announce it.")
            elif name == "notion_control":
                r = await loop.run_in_executor(None, lambda: _action("notion_control")(parameters=args, player=self.ui))
                result = r or "Done."
            elif name == "termux_control":
                r = await loop.run_in_executor(None, lambda: _action("termux_control")(parameters=args, player=self.ui))
                result = r or "Done."
            elif name == "mission_control":
                if str((args or {}).get("action", "")).lower() == "pull":
                    self.ui.write_log("[bg-start] mission pull+process")
                    run_background(
                        "mission_pull", "mission data",
                        lambda: _action("mission_control")(parameters=args, player=self.ui),
                        log=self.ui.write_log,
                    )
                    result = ("Mission kheench raha hoon background me — photos, "
                              "awaaz, Notion sab khud hoga. Hote hi bataunga, sir.")
                else:
                    r = await loop.run_in_executor(None, lambda: _action("mission_control")(parameters=args, player=self.ui))
                    result = r or "Done."
            elif name == "pair_qr":
                def _do_pair_qr():
                    nick = str((args or {}).get("nickname", "") or "").strip().lower().replace(" ", "_")
                    import io as _io
                    import contextlib as _ctx
                    png = ""
                    try:
                        from actions import nostr_link as _nx
                        buf = _io.StringIO()
                        with _ctx.redirect_stdout(buf):
                            png = _nx.offer_qr(nickname=nick)
                    except Exception as e:
                        # fallback: purana v1 QR (pair invalidate karta hai)
                        try:
                            from actions.companion_link import pair_new, print_qr
                            p = pair_new()
                            buf = _io.StringIO()
                            with _ctx.redirect_stdout(buf):
                                png = print_qr(p)
                        except Exception:
                            return f"QR failed: {e}"
                    try:
                        import os as _os
                        if isinstance(png, str) and png.lower().endswith(".png") \
                                and _os.path.exists(png):
                            _os.startfile(png)
                        # UI dialog me bhi dikhao (agar available ho)
                        try:
                            show_fn = getattr(self.ui, "show_nostr_qr", None)
                            if callable(show_fn):
                                show_fn(png, nick)
                        except Exception:
                            pass
                    except Exception:
                        pass
                    try:
                        self.ui.write_log(f"[pair-qr] QR ready ({nick or 'default'}) — scan karo: {png}")
                    except Exception:
                        pass
                    if nick:
                        return ("QR ban gaya, sir! Ye QR persistent hai — dobara maangne ki zarurat nahi. "
                                f"Device '{nick}' ke liye hai. Phone me REYA app kholo, "
                                "'QR scan karke pair karo' dabao aur screen wala "
                                f"QR scan karo. (File: {png})")
                    return ("QR ban gaya, sir! Ye QR persistent hai — save karke rakho, "
                            "kabhi bhi kisi bhi mobile se scan karke connect ho sakte ho. "
                            "Phone me REYA app kholo, 'QR scan karke pair karo' dabao aur "
                            f"screen wala QR scan karo. (File: {png})")
                r = await loop.run_in_executor(None, _do_pair_qr)
                result = r or "Done."
            elif name == "shutdown_momo":
                self.ui.write_log("SYS: Shutdown requested.")
                self.speak("Goodbye, sir.")

                def _shutdown():
                    import time, sys, os
                    time.sleep(1)
                    os._exit(0)

                threading.Thread(target=_shutdown, daemon=True).start()
            else:
                result = f"Unknown tool: {name}"

        except Exception as e:
            result = f"Tool '{name}' failed: {e}"
            traceback.print_exc()
            self.speak_error(name, e)

        if not self.ui.muted:
            self.ui.set_state("LISTENING")

        print(f"[MOMO] 📤 {name} → {str(result)[:80]}")

        return types.FunctionResponse(
            id=fc.id, name=name,
            response={"result": result}
        )

    async def _send_realtime(self):
        while True:
            msg = await self.out_queue.get()
            await self.session.send_realtime_input(media=msg)

    async def _listen_audio(self):
        print("[MOMO] 🎤 Mic started")
        import sounddevice as sd
        loop = asyncio.get_event_loop()

        def callback(indata, frames, time_info, status):
            with self._speaking_lock:
                momo_speaking = self._is_speaking
            if not momo_speaking and not self.ui.muted:
                data = indata.tobytes()
                loop.call_soon_threadsafe(
                    self.out_queue.put_nowait,
                    {"data": data, "mime_type": "audio/pcm"}
                )

        try:
            with sd.InputStream(
                samplerate=SEND_SAMPLE_RATE,
                channels=CHANNELS,
                dtype="int16",
                blocksize=CHUNK_SIZE,
                callback=callback,
            ):
                print("[MOMO] 🎤 Mic stream open")
                while True:
                    await asyncio.sleep(0.1)
        except Exception as e:
            print(f"[MOMO] ❌ Mic: {e}")
            raise

    async def _receive_audio(self):
        print("[MOMO] 👂 Recv started")
        out_buf, in_buf = [], []

        try:
            while True:
                async for response in self.session.receive():

                    if response.data:
                        self.audio_in_queue.put_nowait(response.data)

                    if response.server_content:
                        sc = response.server_content

                        if sc.output_transcription and sc.output_transcription.text:
                            self.set_speaking(True)
                            txt = _clean_transcription(sc.output_transcription.text)
                            if txt:
                                out_buf.append(txt)

                        if sc.input_transcription and sc.input_transcription.text:
                            txt = _clean_transcription(sc.input_transcription.text)
                            if txt:
                                in_buf.append(txt)

                        if sc.turn_complete:
                            self.set_speaking(False)
                            self._last_turn_ts = time.time()

                            full_in = " ".join(in_buf).strip()
                            if full_in:
                                self.ui.write_log(f"You: {full_in}")
                            in_buf = []

                            full_out = " ".join(out_buf).strip()
                            if full_out:
                                self.ui.write_log(f"Reya: {full_out}")
                            out_buf = []

                            if full_in and len(full_in) > 5:
                                threading.Thread(
                                    target=_update_memory_async,
                                    args=(full_in, full_out),
                                    daemon=True
                                ).start()

                    if response.tool_call:
                        self._last_turn_ts = time.time()
                        fn_responses = []
                        for fc in response.tool_call.function_calls:
                            print(f"[MOMO] 📞 {fc.name}")
                            fr = await self._execute_tool(fc)
                            fn_responses.append(fr)
                        await self.session.send_tool_response(
                            function_responses=fn_responses
                        )

        except Exception as e:
            print(f"[MOMO] ❌ Recv: {e}")
            traceback.print_exc()
            raise

    async def _play_audio(self):
        print("[MOMO] 🔊 Play started")
        import sounddevice as sd
        loop = asyncio.get_event_loop()

        stream = sd.RawOutputStream(
            samplerate=RECEIVE_SAMPLE_RATE,
            channels=CHANNELS,
            dtype="int16",
            blocksize=CHUNK_SIZE,
        )
        stream.start()
        try:
            while True:
                chunk = await self.audio_in_queue.get()
                self.set_speaking(True)
                await asyncio.to_thread(stream.write, chunk)
        except Exception as e:
            print(f"[MOMO] ❌ Play: {e}")
            raise
        finally:
            self.set_speaking(False)
            stream.stop()
            stream.close()

    async def run(self):
        client = _genai().Client(
            api_key=_get_api_key(),
            http_options={"api_version": "v1beta"}
        )

        while True:
            # Purana reconnect flag saaf karo taaki stale trigger na ho
            try:
                self._reconnect_event.clear()
            except Exception:
                pass
            _fast_reconnect = False
            try:
                print("[MOMO] 🔌 Connecting...")
                self.ui.set_state("THINKING")
                config = self._build_config()

                async with (
                    client.aio.live.connect(model=LIVE_MODEL, config=config) as session,
                    asyncio.TaskGroup() as tg,
                ):
                    self.session        = session
                    self._loop          = asyncio.get_event_loop()
                    self.audio_in_queue = asyncio.Queue()
                    self.out_queue      = asyncio.Queue(maxsize=10)

                    print("[REYA] ✅ Connected.")
                    self.ui.set_state("LISTENING")
                    self.ui.write_log("SYS: REYA online.")

                    tg.create_task(self._send_realtime())
                    tg.create_task(self._listen_audio())
                    tg.create_task(self._receive_audio())
                    tg.create_task(self._play_audio())
                    tg.create_task(self._notify_pump())
                    tg.create_task(self._watch_reconnect())

            except* _ReconnectRequested:
                # Voice change → turant nayi voice se reconnect, 3s wait nahi
                # (except* me continue allowed nahi, isliye flag se neeche handle)
                _fast_reconnect = True
                self.session = None
                self.set_speaking(False)
                voice_msg = self._pending_voice or _get_voice_name()
                self._pending_voice = None
                print(f"[MOMO] 🔄 Voice switch → {voice_msg}, reconnecting instantly…")
                try:
                    self.ui.write_log(f"SYS: Voice → {voice_msg}. Reconnected ✅")
                    try:
                        win = getattr(self.ui, "_win", None)
                        if win is not None and hasattr(win, "_voice_status"):
                            win._voice_status.setText(f"✅ Voice: {voice_msg} live! Bolke test karo.")
                    except Exception:
                        pass
                except Exception:
                    pass
                self.ui.set_state("THINKING")
            except* Exception as eg:
                print(f"[MOMO] ⚠️ {eg}")
                traceback.print_exception(eg)

            self.session = None
            self.set_speaking(False)
            self.ui.set_state("THINKING")
            if _fast_reconnect:
                print("[MOMO] 🔄 Reconnecting instantly (voice changed)…")
                await asyncio.sleep(0.5)
            else:
                print("[MOMO] 🔄 Reconnecting in 3s...")
                await asyncio.sleep(3)

def main():
    ui = MomoUI("face.png")

    def runner():
        ui.wait_for_api_key()
        momo = MomoLive(ui)
        # Persistent Pair QR auto-ready: baar-baar maangna na pade.
        # Pehli baar (unpaired) QR khud banake khol do + log me path do.
        # Paired hone pe sirf file ready rakho, popup mat kholo.
        try:
            from actions import nostr_link as _nx
            _c = _nx._cfg()
            _png = _nx.ensure_persistent_qr()
            if not _c.get("ph_pub"):
                try:
                    ui.write_log(f"[pair-qr] Auto QR ready — scan karo: {_png}")
                except Exception:
                    pass
                try:
                    import os as _os
                    _os.startfile(_png)
                except Exception:
                    pass
                try:
                    ui.show_nostr_qr(_png, "")
                except Exception:
                    pass
            else:
                try:
                    ui.write_log(f"[pair-qr] Persistent QR ready: {_png} ('QR dikha' bolo kabhi bhi)")
                except Exception:
                    pass
        except Exception as e:
            print(f"[MOMO] ⚠️ auto-QR miss: {e}")
        # Phone webhooks (call/SMS/battery khabar) — background me suno
        try:
            from core.termux_events import start_listener as _tx_listen
            threading.Thread(target=_tx_listen, daemon=True,
                             name="TermuxEvents").start()
        except Exception as e:
            print(f"[MOMO] ⚠️ termux listener miss: {e}")
        try:
            asyncio.run(momo.run())
        except KeyboardInterrupt:
            print("\n🔴 Shutting down...")

    threading.Thread(target=runner, daemon=True).start()
    ui.root.mainloop()


if __name__ == "__main__":
    main()