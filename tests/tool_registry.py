"""The default tool registry, built once for the whole test session.
Definitions are immutable data, so sharing one instance is safe."""

from app.tools.registry import load_registry

TOOL_REGISTRY = load_registry()
