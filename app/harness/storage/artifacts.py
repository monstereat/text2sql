"""Content-addressed artifact storage for large tool outputs.

Only a compact reference and hash should normally enter model context or traces.
The full payload stays on the server under the configured artifact directory.
Artifacts are intentionally not exposed through an unauthenticated HTTP route.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4


@dataclass(frozen=True)
class ArtifactRef:
    artifact_id: str
    relative_path: str
    sha256: str
    content_chars: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "artifact_id": self.artifact_id,
            "relative_path": self.relative_path,
            "sha256": self.sha256,
            "content_chars": self.content_chars,
        }


class ArtifactStore:
    """Persist JSON payloads by an opaque ID, never by user-controlled names."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def write_json(self, namespace: str, payload: Any) -> ArtifactRef:
        artifact_id = uuid4().hex
        safe_namespace = "".join(
            character if character.isalnum() or character in {"-", "_"} else "_"
            for character in namespace
        )[:80] or "artifact"
        relative_path = f"{safe_namespace}/{artifact_id}.json"
        path = self.root / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        content = json.dumps(payload, ensure_ascii=False, default=str)
        path.write_text(content, encoding="utf-8")
        return ArtifactRef(
            artifact_id=artifact_id,
            relative_path=relative_path,
            sha256=hashlib.sha256(content.encode("utf-8")).hexdigest(),
            content_chars=len(content),
        )
