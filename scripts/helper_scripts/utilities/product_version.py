###############################################################################
#
# Licensed Materials - Property of IBM
#
# (C) Copyright IBM Corp. 2026. All Rights Reserved.
#
# US Government Users Restricted Rights - Use, duplication or
# disclosure restricted by GSA ADP Schedule Contract with IBM Corp.
#
###############################################################################

from pathlib import Path

import toml

# scripts/helper_scripts/utilities/product_version.py -> container-samples/version.toml
_VERSION_TOML = Path(__file__).resolve().parents[3] / "version.toml"


def read_product_version(section: str = None) -> str:
    """Return VERSION from version.toml (the single source of truth).

    Used by every CLI for its banner and ``--version`` flag so the value is never
    hardcoded. With no ``section`` the top-level VERSION is returned; pass a
    section name (e.g. "model-gateway") for a per-component VERSION.
    Returns "unknown" if the value cannot be read.
    """
    try:
        data = toml.loads(_VERSION_TOML.read_text(encoding="utf-8"))
        if section:
            data = data[section]
        return data["VERSION"].split("-")[0]
    except Exception:
        return "unknown"
