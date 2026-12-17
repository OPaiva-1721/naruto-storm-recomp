"""recompkit -- toolchain-agnostic recompilation port pipeline.

Layers:

* kit      -- discovery, planning, staged execution, verification, evidence.
              Knows nothing about any game or any lifter/runtime.
* backend  -- a directory with ``backend.toml`` (+ optional ``adapter.py``).
              Knows how to lift and build, not which game.
* port     -- a directory with ``port.toml`` (+ game source).
              Knows what the game is, not how to build it.
"""

__version__ = "0.1.0"

#: Version of the manifest/stage schema. Bump when the on-disk format changes
#: in a way older kit versions cannot read.
SCHEMA_VERSION = 1
