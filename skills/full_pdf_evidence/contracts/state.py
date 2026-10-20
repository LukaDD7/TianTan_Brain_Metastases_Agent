"""This library owns immutable on-disk snapshots, not a LangGraph clinical channel."""
from dataclasses import dataclass

@dataclass(frozen=True)
class SnapshotIdentity:
    manifest_sha256: str
    index_sha256: str
    encoder_revision: str
    parser_version: str
