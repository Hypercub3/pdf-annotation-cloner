"""Portable application directory and JSON settings management."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


def get_app_dir() -> Path:
    """Return the portable application root directory.

    Priority:
    1. ``PDF_CLONER_HOME`` environment variable (useful for testing/isolation).
    2. Executable parent directory when frozen via PyInstaller.
    3. Repository root (3 levels up from ``src/pdf_cloner/portable.py``).
    """
    env_home = os.environ.get("PDF_CLONER_HOME")
    if env_home:
        return Path(env_home).expanduser().resolve()
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent.parent


def get_config_dir() -> Path:
    """Return the portable ``config`` directory next to the app/executable."""
    return get_app_dir() / "config"


@dataclass
class PortableSettings:
    """User preferences persisted in ``<app_dir>/config/settings.json``."""

    last_source_dir: str = ""
    last_target_dir: str = ""
    last_output_dir: str = ""
    last_bundle_dir: str = ""
    last_manifest_dir: str = ""
    default_batch_mapping_mode: str = "identity"
    alignment_mode: str = "page_box"
    unmapped_policy: str = "preserve_unlinked"
    categories: dict[str, bool] = field(
        default_factory=lambda: {
            "outline": True,
            "links": True,
            "page_labels": True,
            "annotations": True,
            "metadata": False,
        }
    )
    merge_policies: dict[str, str] = field(
        default_factory=lambda: {
            "outline": "replace",
            "links": "merge",
            "page_labels": "replace",
            "annotations": "merge",
            "metadata": "merge",
        }
    )
    in_place: bool = False
    create_backup: bool = True
    window_geometry_b64: str = ""
    splitter_sizes: list[int] = field(default_factory=lambda: [340, 860])
    queue_splitter_sizes: list[int] = field(default_factory=lambda: [210, 560])
    left_right_splitter_sizes: list[int] = field(default_factory=lambda: [560, 800])
    left_vsplitter_sizes: list[int] = field(default_factory=lambda: [420, 280])
    top_hsplitter_sizes: list[int] = field(default_factory=lambda: [275, 275])
    include_subfolders_on_drop: bool = True
    settings_collapsed: bool = False
    table_column_widths: dict[str, list[int]] = field(default_factory=dict)
    recent_sources: list[str] = field(default_factory=list)
    recent_targets: list[str] = field(default_factory=list)

    @classmethod
    def config_path(cls) -> Path:
        """Return the full path to ``settings.json``."""
        return get_config_dir() / "settings.json"

    @classmethod
    def load(cls) -> PortableSettings:
        """Load settings from ``config/settings.json``, returning defaults on any error."""
        path = cls.config_path()
        if not path.is_file():
            return cls()
        try:
            raw: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return cls()

        defaults = cls()
        for key in (
            "last_source_dir",
            "last_target_dir",
            "last_output_dir",
            "last_bundle_dir",
            "last_manifest_dir",
            "default_batch_mapping_mode",
            "alignment_mode",
            "unmapped_policy",
            "in_place",
            "create_backup",
            "window_geometry_b64",
            "include_subfolders_on_drop",
            "settings_collapsed",
        ):
            if key in raw and isinstance(raw[key], type(getattr(defaults, key))):
                setattr(defaults, key, raw[key])

        if isinstance(raw.get("categories"), dict):
            for k, v in raw["categories"].items():
                if k in defaults.categories and isinstance(v, bool):
                    defaults.categories[k] = v

        if isinstance(raw.get("merge_policies"), dict):
            for k, v in raw["merge_policies"].items():
                if k in defaults.merge_policies and isinstance(v, str):
                    defaults.merge_policies[k] = v

        for list_attr in (
            "splitter_sizes",
            "queue_splitter_sizes",
            "left_right_splitter_sizes",
            "left_vsplitter_sizes",
            "top_hsplitter_sizes",
        ):
            val = raw.get(list_attr)
            if isinstance(val, list) and all(isinstance(x, int) for x in val):
                setattr(defaults, list_attr, val)

        raw_widths = raw.get("table_column_widths")
        if isinstance(raw_widths, dict):
            cleaned_widths: dict[str, list[int]] = {}
            for k, v in raw_widths.items():
                if isinstance(k, str) and isinstance(v, list) and all(isinstance(x, int) for x in v):
                    cleaned_widths[k] = v
            defaults.table_column_widths = cleaned_widths

        for list_key in ("recent_sources", "recent_targets"):
            val = raw.get(list_key)
            if isinstance(val, list):
                setattr(defaults, list_key, [str(x) for x in val[:10]])

        return defaults

    def save(self) -> bool:
        """Persist settings to ``config/settings.json``; returns False if directory is read-only."""
        path = self.config_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = path.with_suffix(".json.tmp")
            tmp_path.write_text(
                json.dumps(asdict(self), indent=2),
                encoding="utf-8",
            )
            os.replace(tmp_path, path)
            return True
        except OSError:
            return False

    def record_recent(self, kind: str, file_path: str) -> None:
        """Record a recently opened source or target path."""
        attr = "recent_sources" if kind == "source" else "recent_targets"
        items = [p for p in getattr(self, attr) if p != file_path]
        items.insert(0, file_path)
        setattr(self, attr, items[:10])
