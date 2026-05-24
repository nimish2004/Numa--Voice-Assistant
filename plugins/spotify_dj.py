"""
Spotify DJ Plugin for Numa — adds genre playback and DJ mode.

Intents:
  play_genre → {"parameters": {"genre": "jazz"}}
  dj_mode    → no parameters
"""

import subprocess
import time

GENRES = [
    "jazz", "rock", "pop", "classical", "hip hop", "r&b", "electronic",
    "country", "metal", "indie", "lo-fi", "ambient", "soul", "blues",
]


def register(context):
    """
    Called by Numa on startup.
    Returns plugin registration dict.
    """
    return {
        "intents": {
            "play_genre": lambda data: play_genre(data, context),
            "dj_mode": lambda data: dj_mode(data, context),
        },
        "rules": [detect_genre_intent],
        "llm_hint": """SPOTIFY_DJ:
              play_genre -> parameters: {"genre": "<genre name>"}
              dj_mode    -> no parameters (shuffle across genres)""",
    }


def play_genre(data: dict, context):
    """Play a specific genre on Spotify."""
    genre = (
        data.get("parameters", {}).get("genre", "")
        or data.get("genre", "")
    ).strip() or "pop"

    context.speak(f"Playing {genre} on Spotify.")
    context.logger.info(f"play_genre: {genre}")

    try:
        subprocess.Popen(["spotify"])
        time.sleep(1.5)

        import pyautogui

        pyautogui.hotkey("ctrl", "l")
        time.sleep(0.3)
        pyautogui.write(f"genre:{genre}", interval=0.05)
        pyautogui.press("enter")

    except Exception as e:
        context.logger.error(f"play_genre failed: {e}")


def dj_mode(data: dict, context):
    """Activate DJ mode (continuous genre shuffle)."""
    context.speak("DJ mode activated. Shuffling through genres for you.")
    context.logger.info("dj_mode: activated")

    try:
        subprocess.Popen(["spotify"])
        time.sleep(1.5)

        import pyautogui

        pyautogui.hotkey("ctrl", "shift", "s")

    except Exception as e:
        context.logger.error(f"dj_mode failed: {e}")


def detect_genre_intent(text: str) -> dict | None:
    """
    Rule function: detect genre-playback intents offline.
    Examples: "play jazz", "play some rock", "dj mode"
    """
    text_lower = text.lower().strip()

    if not ("play" in text_lower or "dj" in text_lower):
        return None

    for genre in GENRES:
        if genre in text_lower:
            if any(w in text_lower for w in ["dj", "shuffle", "all", "mode"]):
                continue
            return {
                "type": "task",
                "intent": "play_genre",
                "parameters": {"genre": genre},
            }

    if any(w in text_lower for w in ["dj mode", "dj", "shuffle", "genre shuffle"]):
        return {
            "type": "task",
            "intent": "dj_mode",
            "parameters": {},
        }

    return None
