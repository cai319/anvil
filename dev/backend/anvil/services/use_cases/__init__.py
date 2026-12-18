"""Application use cases: permissions, transactions and audit ownership.

HTTP/CLI adapters translate protocol input into these calls and translate
results back; domain services remain below this layer. Modules are imported
explicitly by callers (this package stays lazy to respect the import lint).
"""
from __future__ import annotations
