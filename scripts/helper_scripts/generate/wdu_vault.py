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

"""
HashiCorp Vault helpers for WDU (Enhanced Extraction) secrets.

Renders the SecretProviderClass (SPC) YAML and the Vault import JSON for the
WDU user-defined secrets, using the same template (``secretproviderclass.j2``),
``secretPath`` rule and JSON layout as the Content generator
(``GenerateSecrets.render_secretproviderclass_template`` /
``GenerateSecrets.create_vault_secret_json``).

Public API:
    resolve_vault_settings(wdu_props, deployment_props, namespace="") -> VaultSettings
    write_spc(settings, namespace, secret_name, secret_keys, secret_store_type, ...) -> str
    write_json(settings, namespace, secret_name, data, ...) -> str
"""

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, Mapping, Optional

import jinja2

WDU_OWNED_BY = "ibm-ccx-wdu-services-operator"
WDU_BACKUP_LABEL_KEY = "cp4ba.ibm.com/backup-type"

SECRET_STORE_TYPE_SECRET = "secret"
SECRET_STORE_TYPE_CERTIFICATE = "certificate"

DEFAULT_VAULT_PATH = "secret/data"

_PLACEHOLDER = "<Required>"
_TEMPLATE_FOLDER = Path(__file__).resolve().parent / "templates"


@dataclass(frozen=True)
class VaultSettings:
    """Resolved Vault connection settings for WDU."""
    enabled: bool = False
    url: str = ""
    role: str = ""
    path: str = DEFAULT_VAULT_PATH
    cert_path: str = ""


def _clean(value: Any) -> str:
    """Return a stripped string, treating None and the '<Required>' placeholder as empty."""
    if value is None:
        return ""
    value = str(value).strip()
    return "" if value == _PLACEHOLDER else value


def _settings_from(source: Mapping[str, Any], namespace: str) -> VaultSettings:
    return VaultSettings(
        enabled=True,
        url=_clean(source.get("VAULT_URL")),
        role=_clean(source.get("VAULT_ROLE")) or (f"{namespace}-role" if namespace else ""),
        path=_clean(source.get("VAULT_PATH")) or DEFAULT_VAULT_PATH,
        cert_path=_clean(source.get("VAULT_CERT_PATH")),
    )


def resolve_vault_settings(
    wdu_props: Optional[Mapping[str, Any]],
    deployment_props: Optional[Mapping[str, Any]],
    namespace: str = "",
) -> VaultSettings:
    """
    Resolve the Vault settings for WDU.

    Args:
        wdu_props: ``ReadPropWDU.to_dict()``. Vault keys live in the nested ``"vault"`` table
            (``VAULT_ENABLED``, ``VAULT_URL``, ``VAULT_ROLE``, ``VAULT_PATH``, ``VAULT_CERT_PATH``).
        deployment_props: ``ReadPropDeployment.to_dict()``. Vault keys are flat, top-level keys
            of ``ccx-deployment.toml`` (same key names). May be None/empty when Content is not selected.
        namespace: Used for the default role ``<namespace>-role`` when ``VAULT_ROLE`` is missing.

    Returns:
        VaultSettings. ``deployment_props`` wins when it has ``VAULT_ENABLED`` true; otherwise
        ``wdu_props["vault"]`` is used. ``enabled`` is False when neither enables Vault.
    """
    if deployment_props and deployment_props.get("VAULT_ENABLED", False) is True:
        return _settings_from(deployment_props, namespace)

    wdu_vault = (wdu_props or {}).get("vault", {})
    if isinstance(wdu_vault, Mapping) and wdu_vault.get("VAULT_ENABLED", False) is True:
        return _settings_from(wdu_vault, namespace)

    return VaultSettings(enabled=False)


def _vault_folder(namespace: str, sub_folder: str) -> str:
    # Same layout as GenerateSecrets: generatedFiles/<ns>/vault/{json-data,secret-provider-classes}
    return os.path.join(os.getcwd(), "generatedFiles", namespace, "vault", sub_folder)


def _template_env() -> jinja2.Environment:
    # Same options as GenerateSecrets so the shared template renders identically.
    return jinja2.Environment(loader=jinja2.FileSystemLoader(str(_TEMPLATE_FOLDER)), trim_blocks=True)


def render_spc(
    settings: VaultSettings,
    namespace: str,
    secret_name: str,
    secret_keys: Iterable[str],
    secret_store_type: str,
) -> str:
    """Render a WDU SecretProviderClass using ``secretproviderclass.j2``."""
    # secretPath is built exactly as Content does: <VAULT_PATH>/<secret-name>
    objects = [
        {"objectName": key, "secretPath": f"{settings.path}/{secret_name}", "secretKey": key}
        for key in secret_keys
    ]
    return _template_env().get_template("secretproviderclass.j2").render(
        secret_name=secret_name,
        spc_namespace=namespace,
        backup_label_key=WDU_BACKUP_LABEL_KEY,
        vault_url=settings.url,
        vault_role=settings.role,
        vault_cert_path=settings.cert_path,
        objects=objects,
        secret_store_type=secret_store_type,
        owned_by=WDU_OWNED_BY,
    )


def write_spc(
    settings: VaultSettings,
    namespace: str,
    secret_name: str,
    secret_keys: Iterable[str],
    secret_store_type: str,
    folder: Optional[str] = None,
) -> str:
    """
    Write ``<folder>/<secret_name>.yaml``.

    Args:
        secret_store_type: ``"secret"`` or ``"certificate"`` (explicit per call).
        folder: Defaults to ``generatedFiles/<namespace>/vault/secret-provider-classes``.

    Returns:
        The path of the written file.
    """
    if secret_store_type not in (SECRET_STORE_TYPE_SECRET, SECRET_STORE_TYPE_CERTIFICATE):
        raise ValueError(f"secret_store_type must be 'secret' or 'certificate', got {secret_store_type!r}")
    folder = folder or _vault_folder(namespace, "secret-provider-classes")
    os.makedirs(folder, exist_ok=True)
    filepath = os.path.join(folder, secret_name + ".yaml")
    with open(filepath, "w+") as file:
        file.write(render_spc(settings, namespace, secret_name, secret_keys, secret_store_type))
    return filepath


def write_json(
    settings: VaultSettings,
    namespace: str,
    secret_name: str,
    data: Dict[str, Any],
    folder: Optional[str] = None,
) -> str:
    """
    Write ``<folder>/<secret_name>.json`` with plain-text (not base64) values.

    Layout matches ``GenerateSecrets.create_vault_secret_json``: a ``_comment`` followed by the data.

    Args:
        data: Secret key -> plain-text value (non-strings are converted with ``str()``).
        folder: Defaults to ``generatedFiles/<namespace>/vault/json-data``.

    Returns:
        The path of the written file.
    """
    folder = folder or _vault_folder(namespace, "json-data")
    os.makedirs(folder, exist_ok=True)
    filepath = os.path.join(folder, secret_name + ".json")
    content = {"_comment": f"Vault secret data for: {secret_name}. Import to path: {settings.path}/{secret_name}"}
    content.update({key: value if isinstance(value, str) else str(value) for key, value in data.items()})
    with open(filepath, "w") as file:
        json.dump(content, file, indent=2)
    return filepath
