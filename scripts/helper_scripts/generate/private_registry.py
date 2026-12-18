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
Private registry (airgap) overrides for generated custom resources.

Operators build workload image names from ``sc_image_repository`` as
``<sc_image_repository>/<leaf-name>``.  That matches a *flattened* registry layout
(load_images.py with FLATTEN_PATH=true), so for Content and AI Services the
registry-wide field is all that is needed.  When load_images.py keeps the source path
(the default), the images live at ``<registry>/cp/cp4a/fncm/cpe`` and so on, so each
component needs an explicit ``image.repository`` in addition to ``sc_image_repository``.

WDU is the exception: its operator ignores ``sc_image_repository`` for wdu_runtime and
wdu_models and uses ``ccx_wdu_configuration.image.repository`` (default
``cp.icr.io/cp/cp4a/iadp``), so that field is set for both layouts.

Redis builds ``<docker_registry_prefix>/<leaf-name>`` (``<registry>/cp`` when the path is
kept, ``<registry>`` when flattened).  Model Gateway always renders
``<docker_registry_prefix>/<docker_registry_namespace_cpd>/go-proxy``, which cannot match a
flattened registry; a warning is logged in that case.

The overrides are applied only when the airgap choice is *private registry*.  deploy_operator.py
resolves the airgap settings once (interactive answers or the silent config) and saves them per
namespace in ``airgapDetails/<namespace>/airgap_configuration.toml``: IMAGE_SOURCE
("private_registry", "mirror" or "connected"), plus PRIVATE_REGISTRY_URL and FLATTEN_PATH for
the airgapped choices.  The same resolved values drive the operator Helm values, so both layouts
always agree.  ``load_registry_config`` turns the file into a ``RegistryConfig`` that
prerequisites.py passes explicitly to every generator.  It returns None unless IMAGE_SOURCE is
"private_registry", so mirror and connected deployments (or a missing file) keep the default
image locations.

imageDetails.toml (written by load_images.py) is not namespace specific.  It only supplies the
image list (used for the Pooler image and the mirror IDMS).
"""
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import toml
from ruamel.yaml import CommentedMap

PRIVATE_REGISTRY_KEY = "PRIVATE_REGISTRY_URL"
FLATTEN_PATH_KEY = "FLATTEN_PATH"
# Airgap choice saved by deploy_operator.py in airgapDetails/<namespace>/airgap_configuration.toml.
# Generated CRs are only pointed at the private registry when it is IMAGE_SOURCE_PRIVATE_REGISTRY.
IMAGE_SOURCE_KEY = "IMAGE_SOURCE"
IMAGE_SOURCE_PRIVATE_REGISTRY = "private_registry"
IMAGE_SOURCE_MIRROR = "mirror"
IMAGE_SOURCE_CONNECTED = "connected"
AIRGAP_DETAILS_DIR = "airgapDetails"
AIRGAP_CONFIGURATION_FILE = "airgap_configuration.toml"
# load_images.py writes imageDetails/imageDetails.toml next to the scripts, so every reader uses the
# same location whatever directory the scripts are run from.
IMAGE_DETAILS_DIR = Path(__file__).resolve().parents[2] / "imageDetails"
IMAGE_DETAILS_FILE = IMAGE_DETAILS_DIR / "imageDetails.toml"

# Content: component -> (CR section, key inside the section or None, image path in the registry)
# "ecm" components live under ecm_configuration.<component>.image.repository;
# the others have their own <x>_configuration.image.repository.
_CONTENT_ECM = {
    "cpe": "cp/cp4a/fncm/cpe",
    "css": "cp/cp4a/fncm/css",
    "cmis": "cp/cp4a/fncm/cmis",
    "graphql": "cp/cp4a/fncm/graphql",
    "tm": "cp/cp4a/fncm/taskmgr",
    "es": "cp/cp4a/fncm/extshare",
}
_CONTENT_OTHER = {
    "ban": ("navigator_configuration", "cp/cp4a/ban/navigator"),
    "ccxmo": ("ccxmo_configuration", "cp/cp4a/ban/ccxmo"),
    "ier": ("ier_configuration", "cp/cp4a/ier/ier"),
    "iccsap": ("iccsap_configuration", "cp/cp4a/iccsap/iccsap"),
}
_KEYTOOL_IMAGE = "cp/cp4a/common/dba-keytool-initcontainer"

# AI Services sections verified against a live cluster.
_AI_SERVICES = {
    "core_mcp_server_configuration": "cp/cp4a/fncm/core-mcp-server",
    "guided_search_mcp_server_configuration": "cp/cp4a/fncm/guided-search-mcp-server",
    "legal_hold_mcp_server_configuration": "cp/cp4a/fncm/legal-mcp-server",
    "redaction_mcp_server_configuration": "cp/cp4a/fncm/redact-mcp-server",
    "reasoning_service_configuration": "cp/cp4a/fncm/reasoning-services",
}
_WDU_IMAGE_PARENT = "cp/cp4a/iadp"
_REDIS_REGISTRY_SUFFIX = "cp"
_POOLER_IMAGE_KEY = "IBM-PG-POOLER"


def normalize_registry(value: Any) -> str:
    """Return ``host[:port][/path]`` without scheme or trailing slash, or '' if unset."""
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if not value or value.startswith("<"):
        return ""
    value = re.sub(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", "", value)
    return value.rstrip("/")


def _load_image_details(path: Optional[Path] = None) -> Dict:
    path = Path(path) if path else IMAGE_DETAILS_FILE
    try:
        return toml.load(path) if path.exists() else {}
    except Exception:
        return {}


def airgap_configuration_path(namespace: str, base_dir: Optional[Any] = None) -> Path:
    """``<base_dir or cwd>/airgapDetails/<namespace>/airgap_configuration.toml``."""
    return Path(base_dir or Path.cwd()) / AIRGAP_DETAILS_DIR / (namespace or "default") / AIRGAP_CONFIGURATION_FILE


def save_airgap_configuration(namespace: str, image_source: str, registry: str = "",
                              flatten: bool = False, base_dir: Optional[Any] = None) -> Path:
    """
    Save the airgap settings deploy_operator.py resolved for ``namespace``.

    This is the only place the layout (flatten or keep path) and registry for a deployment are
    recorded, so the operator Helm values and the generated CRs cannot disagree.  The file is
    overwritten on every run, so it never keeps a stale choice.
    """
    path = airgap_configuration_path(namespace, base_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    data: Dict[str, Any] = {IMAGE_SOURCE_KEY: image_source}
    if image_source != IMAGE_SOURCE_CONNECTED:
        data[PRIVATE_REGISTRY_KEY] = normalize_registry(registry)
        data[FLATTEN_PATH_KEY] = bool(flatten)
    with open(path, "w", encoding="utf-8") as f:
        toml.dump(data, f)
    return path


@dataclass(frozen=True)
class RegistryConfig:
    """
    Private registry settings for generated CRs, resolved once and passed to every generator.

    ``flatten`` is True when the registry holds ``<registry>/<leaf-name>`` images and False when
    the source path is kept.  ``image_details`` is the parsed imageDetails.toml (used for the
    Pooler image).
    """
    registry: str
    flatten: bool = False
    image_details: Dict = field(default_factory=dict, compare=False)

    def summary(self) -> Tuple[str, str]:
        """(registry, layout) for log messages."""
        return self.registry, "flatten" if self.flatten else "keep path"


def load_registry_config(airgap_file: Any, image_details_file: Optional[Any] = None) -> Optional[RegistryConfig]:
    """
    Read the airgap settings deploy_operator.py saved for a namespace (``airgap_file``, see
    ``airgap_configuration_path``).

    Returns None - meaning generated CRs keep their default image locations - unless the
    saved airgap choice is a private registry and a registry is set.  Mirror and connected
    deployments, a missing file, and anything load_images.py wrote to imageDetails.toml
    therefore never produce registry overrides.  ``image_details_file`` (default
    ``IMAGE_DETAILS_FILE``) only supplies the image list used for the Pooler image.
    """
    try:
        airgap = toml.load(airgap_file) if Path(airgap_file).exists() else {}
    except Exception:
        airgap = {}
    if airgap.get(IMAGE_SOURCE_KEY) != IMAGE_SOURCE_PRIVATE_REGISTRY:
        return None
    registry = normalize_registry(airgap.get(PRIVATE_REGISTRY_KEY))
    if not registry:
        return None
    image_details = _load_image_details(Path(image_details_file) if image_details_file else None)
    return RegistryConfig(registry=registry, flatten=airgap.get(FLATTEN_PATH_KEY) is True,
                          image_details=image_details)


def _set_path(node: CommentedMap, keys: List[str], value: Any) -> None:
    for key in keys[:-1]:
        child = node.get(key)
        if not isinstance(child, dict):
            child = CommentedMap()
            node[key] = child
        node = child
    node[keys[-1]] = value


def _set_image(spec: CommentedMap, section: List[str], registry: str, path: str) -> None:
    _set_path(spec, section + ["image", "repository"], f"{registry}/{path}")


def apply_content_registry(spec: CommentedMap, config: Optional[RegistryConfig]) -> None:
    """Point the Content CR spec at the private registry."""
    if not config:
        return
    registry = config.registry
    shared = spec.get("shared_configuration")
    if shared is None:
        shared = CommentedMap()
        spec["shared_configuration"] = shared
    shared["sc_image_repository"] = registry
    if config.flatten:
        return  # operators build <sc_image_repository>/<leaf-name>, which is the flattened layout

    _set_path(shared, ["images", "keytool_init_container", "repository"], f"{registry}/{_KEYTOOL_IMAGE}")
    enabled = spec.get("content_optional_components", {}) or {}
    for component, path in _CONTENT_ECM.items():
        if enabled.get(component):
            _set_image(spec, ["ecm_configuration", component], registry, path)
    for component, (section, path) in _CONTENT_OTHER.items():
        if enabled.get(component):
            _set_image(spec, [section], registry, path)


def apply_ai_services_registry(spec: CommentedMap, config: Optional[RegistryConfig]) -> None:
    """Point the AI Services CR spec at the private registry."""
    if not config:
        return
    spec["shared_configuration"]["sc_image_repository"] = config.registry
    if config.flatten:
        return
    for section, path in _AI_SERVICES.items():
        _set_image(spec, [section], config.registry, path)


def apply_wdu_registry(spec: CommentedMap, config: Optional[RegistryConfig]) -> None:
    """Point the WDU CR spec at the private registry.

    The WDU operator does not derive wdu_runtime / wdu_models from sc_image_repository; it
    appends them to ccx_wdu_configuration.image.repository (default cp.icr.io/cp/cp4a/iadp).
    That field is therefore always set: to the registry root when flattened, or to
    <registry>/cp/cp4a/iadp when the source path is kept.
    """
    if not config:
        return
    registry = config.registry
    spec["shared_configuration"]["sc_image_repository"] = registry
    repository = registry if config.flatten else f"{registry}/{_WDU_IMAGE_PARENT}"
    _set_path(spec, ["ccx_wdu_configuration", "image", "repository"], repository)


def apply_model_gateway_registry(spec: CommentedMap, config: Optional[RegistryConfig], logger=None) -> None:
    """Model Gateway builds <docker_registry_prefix>/<docker_registry_namespace_cpd>/<image>."""
    if not config:
        return
    registry = config.registry
    spec["docker_registry_prefix"] = registry
    shared = spec.get("shared_configuration")
    if shared is not None and "sc_image_repository" in shared:
        shared["sc_image_repository"] = registry
    elif config.flatten and logger:
        logger.warning(
            "Private registry images were loaded with FLATTEN_PATH=true, but the Model Gateway operator "
            "always pulls go-proxy from <docker_registry_prefix>/<docker_registry_namespace_cpd>/go-proxy "
            "(%s/%s/go-proxy). Make go-proxy available at that path in the registry, or load images "
            "without flattening the path.",
            registry, spec.get("docker_registry_namespace_cpd", "cp/cpd"),
        )


def apply_redis_registry(spec: CommentedMap, config: Optional[RegistryConfig]) -> None:
    """Redis builds <docker_registry_prefix>/<image>; <registry>/cp when the path is kept."""
    if not config:
        return
    spec["docker_registry_prefix"] = (
        config.registry if config.flatten else f"{config.registry}/{_REDIS_REGISTRY_SUFFIX}")


def _pooler_image(config: RegistryConfig, logger=None) -> Optional[str]:
    entry = config.image_details.get(_POOLER_IMAGE_KEY, {})
    repository, digest = entry.get("REPOSITORY"), entry.get("DIGEST")
    if not repository or not digest:
        if logger:
            logger.warning(f"{_POOLER_IMAGE_KEY} not found in imageDetails.toml; pooler image not overridden")
        return None
    parts = repository.split("/", 1)
    source_path = parts[1] if len(parts) == 2 else repository
    if config.flatten:
        source_path = source_path.rsplit("/", 1)[-1]
    return f"{config.registry}/{source_path}@{digest}"


def apply_pooler_registry(spec: CommentedMap, config: Optional[RegistryConfig],
                          pull_secret: str = "ibm-entitlement-key", logger=None) -> None:
    """Override the pgbouncer image (the Pooler CR does not follow any registry setting)."""
    if not config:
        return
    image = _pooler_image(config, logger)
    if not image:
        return
    _set_path(spec, ["template", "spec", "imagePullSecrets"], [CommentedMap({"name": pull_secret})])
    # The pooler template already defines the pgbouncer container (resources); only set its image.
    pod_spec = spec["template"]["spec"]
    containers = pod_spec.get("containers")
    if not isinstance(containers, list):
        containers = []
        pod_spec["containers"] = containers
    container = next((c for c in containers if c.get("name") == "pgbouncer"), None)
    if container is None:
        container = CommentedMap()
        container["name"] = "pgbouncer"
        containers.append(container)
    container["image"] = image


# ---------------------------------------------------------------------------
# ImageDigestMirrorSet (mirror configuration)
# ---------------------------------------------------------------------------

IDMS_NAME = "ibm-ccx-idms"
IDMS_FILE_NAME = "ibm-ccx-idms.yaml"


def _repository_path(repository: str) -> str:
    """Source repository without its registry host (mirrors load_images.py keep-path naming)."""
    segments = repository.split("/")
    first = segments[0]
    if len(segments) > 1 and ("." in first or ":" in first or first == "localhost"):
        segments = segments[1:]
    return "/".join(segments)


# Production source registry for each top-level path.  imageDetails.toml may hold dev hosts
# (e.g. preprod.icr.io); the IDMS must always redirect the production registries.
_PRODUCTION_HOSTS = {"cp": "cp.icr.io", "cpopen": "icr.io"}


def _production_source(repository: str) -> str:
    """Rewrite the registry host to cp.icr.io (cp/...) or icr.io (cpopen/...); other hosts are kept."""
    path = _repository_path(repository)
    host = _PRODUCTION_HOSTS.get(path.split("/", 1)[0])
    if host:
        return f"{host}/{path}"
    return repository


def _mirror_scope(source: str) -> str:
    """
    Collapse an image source to ``host/<top-level namespace>`` (cp.icr.io/cp, icr.io/cpopen) so one
    IDMS entry covers every image under it.  Sources without a namespace are kept as they are.
    """
    segments = source.split("/")
    return "/".join(segments[:2]) if len(segments) > 2 else source


def build_idms(registry: str, image_details: Optional[Dict] = None) -> Tuple[Dict, List[str]]:
    """
    Build an ImageDigestMirrorSet for the keep-path layout.  The mirror path equals the source path, so
    all images collapse to one entry per top-level namespace (cp.icr.io/cp and icr.io/cpopen) rather
    than one per image.  Sources are always the production registries (cp.icr.io and icr.io), even
    when imageDetails.toml was generated in dev mode.  Returns (idms, tag_only_images) where
    tag_only_images lists images that have no digest.
    """
    details = _load_image_details() if image_details is None else image_details
    registry = normalize_registry(registry)
    mirrors, tag_only, seen = [], [], set()
    for name, entry in details.items():
        if not isinstance(entry, dict):
            continue
        repository = (entry.get("REPOSITORY") or "").strip()
        if not repository:
            continue
        image_source = _production_source(repository.rstrip("/"))
        if not entry.get("DIGEST"):
            tag_only.append(name)
        source = _mirror_scope(image_source)
        mirror = f"{registry}/{_repository_path(source)}"
        if source in seen or source == mirror:
            continue
        seen.add(source)
        mirrors.append({"source": source, "mirrors": [mirror]})
    mirrors.sort(key=lambda m: m["source"])
    idms = {
        "apiVersion": "config.openshift.io/v1",
        "kind": "ImageDigestMirrorSet",
        "metadata": {"name": IDMS_NAME},
        "spec": {"imageDigestMirrors": mirrors},
    }
    return idms, tag_only


def write_idms(registry: str, namespace: str, image_details: Optional[Dict] = None) -> Tuple[Optional[Path], int, List[str]]:
    """
    Write generatedFiles/<namespace>/ibm-ccx-idms.yaml.
    Returns (path, number_of_mirrors, tag_only_images); path is None when there is nothing to mirror.
    """
    from ruamel.yaml import YAML

    idms, tag_only = build_idms(registry, image_details)
    count = len(idms["spec"]["imageDigestMirrors"])
    if not count:
        return None, 0, tag_only
    out_dir = Path.cwd() / "generatedFiles" / namespace
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / IDMS_FILE_NAME
    yaml = YAML()
    yaml.default_flow_style = False
    with open(path, "w", encoding="utf-8") as f:
        yaml.dump(idms, f)
    return path, count, tag_only
