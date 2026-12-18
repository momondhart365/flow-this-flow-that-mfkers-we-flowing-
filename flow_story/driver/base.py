"""Flow driver interface: every live interaction with Google Flow goes through this."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..config import MODELS
from ..pool import Account


@dataclass
class GeneratedClip:
    """Result of one generated/downloaded clip."""

    scene_id: str
    path: Path
    duration: float | None = None
    credits_after: float | None = None
    account: str = ""
    handle: dict[str, Any] = field(default_factory=dict)
    meta: dict[str, Any] = field(default_factory=dict)


class FlowDriver(ABC):
    """Interface the generation orchestrator talks to (MockDriver or GFlowCliDriver)."""

    name: str = "base"

    @abstractmethod
    def login_bootstrap(self, account: Account) -> None:
        """Interactive headed login for one account; persists its session outside the repo."""

    @abstractmethod
    def get_credits(self, account: Account) -> float:
        """Read the LIVE credit balance shown in the Flow UI for this account."""

    @abstractmethod
    def generate(
        self,
        account: Account,
        *,
        scene_id: str,
        prompt: str,
        model: str,
        resolution: str,
        seconds: int,
        out_dir: Path,
    ) -> GeneratedClip:
        """Submit one text-to-video generation for `account`, wait, and download the clip.

        Implementations may split the work across wait()/download() internally; the
        orchestrator only relies on this method returning a downloaded clip.
        """

    def wait(self, account: Account, handle: dict[str, Any]) -> None:
        """Wait until a previously submitted generation is terminal (no-op if inline)."""

    def download(self, account: Account, handle: dict[str, Any], dest: Path) -> Path:
        """Materialise a finished clip at `dest` (no-op copy if already downloaded)."""
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        src = Path(handle["local_path"])
        if src.resolve() != dest.resolve():
            dest.write_bytes(src.read_bytes())
        return dest


def gflow_model_alias(model: str) -> str:
    """Map a flow-story model name to the gflow-cli `--model` alias."""
    if model not in MODELS:
        raise ValueError(f"unknown model: {model}")
    return str(MODELS[model]["gflow_model"])
