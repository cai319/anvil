"""Anvil 版本号（单一来源；发布前与 dev/VERSION 保持一致，前端构建时注入）。"""

VERSION = "1.80.10"
VERSION_LABEL = f"v{VERSION}"

# v1.8x #227: public compatibility surface exposed by GET /system/meta.
API_VERSION = "v1.8x"
EVENT_SCHEMA_VERSION = 2
TARGET_SCHEMA_VERSION = 5
