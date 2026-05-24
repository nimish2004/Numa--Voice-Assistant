"""
plugins/ — Plugin system for Numa.

Plugin contract (no class inheritance required):

    def register(context: PluginContext) -> dict:
        return {
            "intents":  {"intent_name": handler_fn},     # required
            "rules":    [rule_fn, ...],                  # optional
            "llm_hint": "PLUGIN: intent_name -> ...",    # optional
        }

Plugin handler signature:
    def my_handler(data: dict) -> None:
        # access data["parameters"][key] or data[key]
        # call context.speak(), context.handle_intent(), etc.

Plugin rule signature:
    def my_rule(text: str) -> dict | None:
        # return {"type": "task", "intent": "...", "parameters": {...}}
        # or None if rule doesn't match
"""

import importlib.util
import logging
import threading
import traceback
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Callable

logger = logging.getLogger(__name__)


@dataclass
class PluginContext:
    """Context provided to plugins at load time."""
    speak: Callable           # tts.speak
    state: ModuleType         # state module
    handle_intent: Callable   # actions.handle_intent
    logger: logging.Logger    # plugin-scoped logger
    settings: object          # config.settings.settings


class PluginManager:
    """Loads and manages plugins from plugins/ folder."""

    def __init__(self):
        self._lock = threading.Lock()
        self._intent_map: dict[str, Callable] = {}
        self._rule_functions: list[Callable] = []
        self._llm_hints: list[str] = []
        self._loaded: bool = False

    def load_all(self, context: PluginContext):
        """Scan plugins/ and load all *.py files (except __*). Thread-safe."""
        with self._lock:
            if self._loaded:
                return

            plugins_dir = Path(__file__).parent
            for plugin_path in sorted(plugins_dir.glob("*.py")):
                if plugin_path.name.startswith("_"):
                    continue
                self._load_one(plugin_path, context)

            self._loaded = True

    def _load_one(self, plugin_path: Path, context: PluginContext):
        """Load and register a single plugin file."""
        name = plugin_path.stem
        try:
            spec = importlib.util.spec_from_file_location(
                f"plugins.{name}", plugin_path
            )
            if not spec or not spec.loader:
                logger.warning(f"Plugin {name}: could not create module spec")
                return

            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)

            if not hasattr(module, "register"):
                logger.warning(f"Plugin {name}: no register() function - skipping")
                return

            registration = module.register(context)
            if not registration:
                logger.warning(f"Plugin {name}: register() returned None")
                return

            self._register(name, registration)
            logger.info(f"Plugin loaded: {name}")

        except Exception as e:
            logger.error(f"Plugin {name} failed to load: {e}")
            logger.debug(traceback.format_exc())

    def _register(self, plugin_name: str, registration: dict):
        """Register intents, rules, and LLM hints from a plugin."""
        intents = registration.get("intents", {})
        for intent_name, handler in intents.items():
            self._intent_map[intent_name] = self._wrap_handler(
                plugin_name, handler
            )

        rules = registration.get("rules", [])
        for rule_fn in rules:
            self._rule_functions.append(self._wrap_rule(plugin_name, rule_fn))

        llm_hint = registration.get("llm_hint", "").strip()
        if llm_hint:
            self._llm_hints.append(llm_hint)

    def _wrap_handler(self, plugin_name: str, handler: Callable) -> Callable:
        """Wrap handler to isolate plugin errors."""

        def safe_handler(data: dict):
            try:
                return handler(data)
            except Exception as e:
                logger.error(
                    f"Plugin {plugin_name}: handler error: {e}",
                    exc_info=True
                )
                from tts import speak
                speak(f"Plugin {plugin_name} encountered an error.")

        return safe_handler

    def _wrap_rule(self, plugin_name: str, rule_fn: Callable) -> Callable:
        """Wrap rule to isolate plugin errors and normalize returns."""

        def safe_rule(text: str) -> dict | None:
            try:
                result = rule_fn(text)
                if result:
                    return result
                return None
            except Exception as e:
                logger.error(
                    f"Plugin {plugin_name}: rule error: {e}",
                    exc_info=True
                )
                return None

        return safe_rule

    def get_intent(self, text: str) -> dict | None:
        """Run all plugin rules. Return first match or None."""
        for rule_fn in self._rule_functions:
            result = rule_fn(text)
            if result:
                return result
        return None

    @property
    def intent_map(self) -> dict[str, Callable]:
        return self._intent_map

    @property
    def llm_hints(self) -> list[str]:
        return self._llm_hints


# Global singleton
plugin_manager = PluginManager()


def load_plugins(context: PluginContext):
    """Load all plugins. Called once on startup."""
    plugin_manager.load_all(context)


__all__ = [
    "PluginContext",
    "PluginManager",
    "plugin_manager",
    "load_plugins",
]
