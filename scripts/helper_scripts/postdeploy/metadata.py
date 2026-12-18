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
Post-deployment object store metadata configuration for IBM Content Cortex AI Services.

The AI Services Reasoning Service exposes a REST endpoint that creates the FileNet
metadata (property templates, classes, document lifecycle policies) AI Services needs
inside an object store:

    POST https://<reasoning service route>/metadata/<object store>/create

The endpoint is authenticated with a Bearer token that is obtained from the OpenID Connect
(OIDC) identity provider with the OAuth2 password grant. The token endpoint is read from
<issuer>/.well-known/openid-configuration, so any OIDC provider works (Keycloak, Entra ID,
Okta, IBM Verify, ADFS, ...). The operation is idempotent: existing artifacts are skipped
and missing ones are created, so it is safe to run more than once.
"""

import atexit
from contextlib import contextmanager
import logging
import os
import re
import tempfile
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set

import questionary
import requests
import urllib3
from questionary import Style
from rich import print
from rich.panel import Panel

from ..utilities.questionary_utils import handle_cancelled_prompt

logger = logging.getLogger(__name__)

# Name of the OpenShift Route the AI Services operator creates for the Reasoning Service
REASONING_SERVICE_ROUTE = "reasoning-service-route"

# FileNet symbolic names only contain letters, digits and underscores. Restricting the
# value also guarantees it can be placed in the request path safely.
OBJECT_STORE_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_]+$")

DISCOVERY_PATH = "/.well-known/openid-configuration"

TOKEN_TIMEOUT_SECONDS = 30
# Creating the metadata can take a while on a first run
METADATA_TIMEOUT_SECONDS = 180

_PROMPT_STYLE = Style([
    ('qmark', 'fg:cyan bold'),
    ('question', 'bold'),
    ('answer', 'fg:cyan bold'),
])

# What the user should check for the HTTP status codes documented for the endpoint
_STATUS_HINTS = {
    401: "The token was rejected. Check the identity provider client, user and password.",
    403: "The user is not allowed to create metadata. Use a user with administrator rights on the object store.",
    404: "The object store name was not recognized. Check the symbolic name of the object store.",
    500: "The Reasoning Service could not complete the request (for example it cannot reach the Content Platform "
         "Engine, or there is a schema conflict). Check the reasoning-service pod logs.",
}


class PostDeployError(Exception):
    """A post-deployment step failed in a way the user needs to act on."""


class TlsVerificationError(PostDeployError):
    """TLS certificate verification failed for an endpoint ("idp" or "service")."""

    def __init__(self, message: str, endpoint: str = ""):
        super().__init__(message)
        self.endpoint = endpoint


class DiscoveryError(PostDeployError):
    """The token endpoint could not be read from the issuer's OIDC discovery document."""


@dataclass
class MetadataSettings:
    """Everything needed to configure metadata. Secrets are excluded from repr()."""
    namespace: str
    object_stores: List[str]
    issuer_url: str
    client_id: str
    username: str
    client_secret: str = field(repr=False, default="")
    password: str = field(repr=False, default="")
    # Optional. Empty means no scope is sent with the token request.
    scopes: str = ""
    # CA certificate file of the identity provider, for a self-signed or private CA
    idp_ca_cert: str = ""
    # CA certificate file of the Reasoning Service. Only for the calls to the Reasoning Service.
    service_ca_cert: str = ""
    # Normally discovered from the issuer. Only set it for providers without discovery.
    token_endpoint: str = ""
    service_url: Optional[str] = None
    tenant_id: Optional[str] = None
    verify_tls: bool = True
    # Used to read CA certificates from the secrets of the deployment. None disables the lookup.
    kube: Any = field(default=None, repr=False, compare=False)
    # endpoint ("idp" / "service") -> name of the secret whose CA certificate is in use
    cluster_ca_secrets: Dict[str, str] = field(default_factory=dict, repr=False, compare=False)
    # endpoints for which the secrets of the deployment were already tried
    cluster_ca_tried: Set[str] = field(default_factory=set, repr=False, compare=False)

    @classmethod
    def from_config(cls, config, namespace: str, service_url: Optional[str]) -> "MetadataSettings":
        """Build settings from a validated PostDeployConfig (silent mode)."""
        return cls(
            namespace=namespace,
            object_stores=list(config.OBJECT_STORES),
            issuer_url=config.ISSUER_URL,
            client_id=config.CLIENT_ID,
            client_secret=config.CLIENT_SECRET,
            username=config.USERNAME,
            password=config.PASSWORD,
            scopes=config.SCOPES,
            idp_ca_cert=config.IDP_CA_CERT,
            service_ca_cert=config.SERVICE_CA_CERT,
            token_endpoint=config.TOKEN_ENDPOINT,
            service_url=service_url,
            tenant_id=config.TENANT_ID,
            verify_tls=config.VERIFY_TLS,
        )


@dataclass
class MetadataResult:
    object_store: str
    ok: bool
    detail: str


# ---------------------------------------------------------------------------
# Input helpers
# ---------------------------------------------------------------------------

def parse_object_stores(text: str) -> List[str]:
    """Split a comma and/or space separated list of object store names, dropping duplicates."""
    names = []
    for name in re.split(r"[,\s]+", text or ""):
        if name and name not in names:
            names.append(name)
    return names


def _validate_object_stores(text: str):
    names = parse_object_stores(text)
    if not names:
        return "Enter at least one object store name."
    invalid = [n for n in names if not OBJECT_STORE_NAME_PATTERN.match(n)]
    if invalid:
        return f"Invalid object store name(s): {', '.join(invalid)}. Use letters, digits and underscores only."
    return True


def _validate_http_url(text: str):
    value = (text or "").strip()
    if value.startswith(("http://", "https://")) and len(value.split("://", 1)[1]) > 0:
        return True
    return "Enter a full URL that starts with https:// (or http://)."


def _validate_required(text: str):
    return True if (text or "").strip() else "A value is required."


def _validate_optional_file(text: str):
    value = (text or "").strip()
    if not value or os.path.isfile(os.path.expanduser(value)):
        return True
    return "File not found. Enter the path of a CA certificate file, or leave empty."


def _ask(prompt):
    return prompt.ask()


# ---------------------------------------------------------------------------
# Reasoning Service URL
# ---------------------------------------------------------------------------

def discover_service_url(kube, namespace: str) -> Optional[str]:
    """
    Return the Reasoning Service URL from its OpenShift Route, or None when the Route
    cannot be found (for example on a non-OpenShift cluster).
    """
    logger.info(f"Looking up Route '{REASONING_SERVICE_ROUTE}' in namespace '{namespace}'")
    route = kube.describe_route(REASONING_SERVICE_ROUTE, namespace)
    spec = (route or {}).get("spec", {})
    host = spec.get("host")
    if not host:
        logger.info(f"Route '{REASONING_SERVICE_ROUTE}' was not found or has no host")
        return None
    scheme = "https" if spec.get("tls") else "http"
    url = f"{scheme}://{host}"
    logger.info(f"Discovered Reasoning Service URL: {url}")
    return url


OBJECT_STORE_HELP = (
    "[bold cyan]🗄️  Object Store Selection[/bold cyan]\n\n"
    "The AI Services metadata (property templates, classes and document lifecycle policies) "
    "is created inside each object store you enter here.\n\n"
    "[bold yellow]💡 Tip: [/bold yellow]Use the object store symbolic name, for example [green]OS1[/green]. "
    "Separate several names with spaces or commas."
)

REASONING_SERVICE_HELP = (
    "[bold cyan]🌐 Reasoning Service URL[/bold cyan]\n\n"
    "The route [yellow]" + REASONING_SERVICE_ROUTE + "[/yellow] was not found in this namespace, "
    "so the URL must be entered manually.\n\n"
    "[bold yellow]💡 Tip: [/bold yellow]It looks like "
    "[green]https://reasoning-service-<namespace>.apps.<cluster-domain>[/green]"
)

ISSUER_URL_HELP = (
    "[bold cyan]🔐 Identity Provider Configuration[/bold cyan]\n\n"
    "AI Services authenticates with an OpenID Connect (OIDC) token. Enter the full issuer URL of "
    "your identity provider. The token endpoint is discovered from it automatically.\n\n"
    "[bold yellow]Examples:[/bold yellow]\n"
    "  • Keycloak:    [green]https://<host>/realms/<realm>[/green]\n"
    "  • Entra ID:    [green]https://login.microsoftonline.com/<tenant-id>/v2.0[/green]\n"
    "  • Okta:        [green]https://<org>.okta.com/oauth2/<server-id>[/green]\n"
    "  • IBM Verify:  [green]https://<tenant>.verify.ibm.com/oauth2[/green]\n"
    "  • ADFS:        [green]https://<host>/adfs[/green]\n\n"
    "[bold yellow]💡 Tip: [/bold yellow]Use the same identity provider that AI Services is configured with."
)

SCOPES_HELP = (
    "[bold cyan]🎯 OAuth Scopes (optional)[/bold cyan]\n\n"
    "Scopes are sent with the token request. [bold]Leave this empty for Keycloak[/bold]: it uses the "
    "default scopes of the client.\n\n"
    "[bold yellow]⚠️  Required by other identity providers:[/bold yellow] Entra ID, Okta and ADFS usually "
    "return no usable token without a scope. Separate several scopes with spaces, for example:\n"
    "  • Entra ID:  [green]api://<application-id>/.default[/green]\n"
    "  • Okta:      [green]openid[/green]"
)

CREDENTIALS_HELP = (
    "[bold cyan]🔑 Client and User Credentials[/bold cyan]\n\n"
    "The script signs in with the OAuth2 password grant, so it needs:\n\n"
    "  • [bold green]An OIDC client[/bold green] that allows the password grant (client ID and secret)\n"
    "  • [bold green]A user[/bold green] with permission to create metadata in the object store(s)\n\n"
    "[bold yellow]💡 Tip: [/bold yellow]The secret and password are not shown, not saved and not written to the log."
)


def _panel(text: str) -> None:
    """Show an information panel in the same style as the prerequisites script."""
    print()
    print(Panel(text, border_style="cyan", padding=(1, 2)))
    print()


def prompt_issuer_url(default: str = "") -> str:
    """Ask for the OIDC issuer URL. It is used as typed, except that a trailing slash is removed."""
    _panel(ISSUER_URL_HELP)
    value = handle_cancelled_prompt(
        questionary.text("Enter the OIDC issuer URL:", default=default, validate=_validate_http_url,
                         style=_PROMPT_STYLE).ask(),
        "Metadata configuration cancelled by user")
    return value.strip().rstrip("/")


# ---------------------------------------------------------------------------
# CA certificates from the deployment
# ---------------------------------------------------------------------------
#
# A private CA or a self-signed certificate is the normal case for the identity provider and
# the Reasoning Service of a deployment, and the deployment already stores the matching public
# certificates in secrets. When a certificate is not trusted, those are tried first. The user is
# only asked for a certificate file when they do not verify it.

# Used for the Reasoning Service when the custom resources do not name a root CA secret
DEFAULT_ROOT_CA_SECRET = "content-root-ca"

ENDPOINT_IDP = "idp"
ENDPOINT_SERVICE = "service"
_ENDPOINT_LABELS = {ENDPOINT_IDP: "identity provider", ENDPOINT_SERVICE: "Reasoning Service"}
_CA_SETTING = {ENDPOINT_IDP: "idp_ca_cert", ENDPOINT_SERVICE: "service_ca_cert"}
CA_CONFIG_KEY = {ENDPOINT_IDP: "IDP_CA_CERT", ENDPOINT_SERVICE: "SERVICE_CA_CERT"}

# Only certificates are ever taken from a secret. Anything else in it, such as a private key, is ignored.
_CERT_BLOCK = re.compile(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", re.DOTALL)


def cluster_ca_secret_names(kube, namespace: str, endpoint: str) -> List[str]:
    """
    Names of the secrets of the deployment that can hold the CA certificate of an endpoint.

    identity provider: trusted_certificate_list of the Content and AI Services custom resources
    Reasoning Service: root_ca_secret of the custom resources, content-root-ca when none is named
    """
    names: List[str] = []

    def add(value):
        if isinstance(value, str) and value and value not in names:
            names.append(value)

    for getter in (kube.get_ai_services_cr, kube.get_fncm_cluster_cr):
        try:
            cr = getter(namespace)
        except Exception as e:
            logger.info(f"Could not read a custom resource to find the CA secrets: {e}")
            cr = None
        shared = ((cr or {}).get("spec") or {}).get("shared_configuration") or {}
        if endpoint == ENDPOINT_IDP:
            for name in shared.get("trusted_certificate_list") or []:
                add(name)
        else:
            add(shared.get("root_ca_secret"))

    if endpoint == ENDPOINT_SERVICE and not names:
        names.append(DEFAULT_ROOT_CA_SECRET)
    return names


@contextmanager
def _quiet_kube_warnings(kube):
    """
    Hide the warnings of the Kubernetes helper from the console while secrets are probed. A listed
    secret without a certificate (such as a signing key) is normal here, not a problem for the user.
    """
    kube_logger = getattr(kube, "_logger", None)
    if not isinstance(kube_logger, logging.Logger):
        yield
        return
    previous = kube_logger.level
    kube_logger.setLevel(logging.ERROR)
    try:
        yield
    finally:
        kube_logger.setLevel(previous)


def cluster_ca_certificates(kube, namespace: str, endpoint: str):
    """
    Return (secret names that held a certificate, PEM text of those certificates).

    Only the public certificate keys of a secret are read, and only certificate blocks are kept,
    so a private key stored next to the certificate is never read into a file or the log.
    """
    used: List[str] = []
    blocks: List[str] = []
    for name in cluster_ca_secret_names(kube, namespace, endpoint):
        try:
            with _quiet_kube_warnings(kube):
                text = kube.download_certificate_from_secret(name, namespace)
        except Exception as e:
            logger.info(f"Could not read secret '{name}': {e}")
            continue
        found = _CERT_BLOCK.findall(text) if isinstance(text, str) else []
        if found:
            used.append(name)
            blocks.extend(found)
        else:
            logger.info(f"Secret '{name}' holds no certificate, skipped")
    return used, ("\n".join(blocks) + "\n") if blocks else ""


def _remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def _write_ca_file(pem: str) -> str:
    """Write public certificates to a private temporary file that is removed when the script ends."""
    fd, path = tempfile.mkstemp(prefix="ccx-ca-", suffix=".pem")
    with os.fdopen(fd, "w") as handle:
        handle.write(pem)
    atexit.register(_remove_quietly, path)
    return path


def use_cluster_ca(settings: "MetadataSettings", endpoint: str) -> List[str]:
    """
    Use the CA certificate stored in the secrets of the deployment for an endpoint.

    Returns the names of the secrets used, or [] when there is nothing to try: no cluster
    connection, a CA certificate is already set (it was chosen explicitly), the secrets were
    already tried for this endpoint, or they hold no certificate. The caller retries the request.
    """
    setting = _CA_SETTING[endpoint]
    if settings.kube is None or endpoint in settings.cluster_ca_tried or getattr(settings, setting):
        return []
    settings.cluster_ca_tried.add(endpoint)

    used, pem = cluster_ca_certificates(settings.kube, settings.namespace, endpoint)
    label = _ENDPOINT_LABELS[endpoint]
    if not pem:
        logger.info(f"No CA certificate for the {label} was found in the secrets of the deployment")
        return []

    setattr(settings, setting, _write_ca_file(pem))
    settings.cluster_ca_secrets[endpoint] = ", ".join(used)
    logger.info(f"Using the CA certificate from secret(s) {', '.join(used)} for the {label}")
    print()
    print(f"[yellow]The {label} certificate is not trusted by this machine. "
          f"Trying the CA certificate from the secret '{', '.join(used)}' in the deployment...[/yellow]")
    return used


def describe_ca(settings: "MetadataSettings", endpoint: str) -> str:
    """Where the CA certificate of an endpoint comes from, for display. Empty when none is set."""
    path = getattr(settings, _CA_SETTING[endpoint])
    if not path:
        return ""
    secrets = settings.cluster_ca_secrets.get(endpoint)
    return f"secret '{secrets}' of the deployment" if secrets else path


def describe_verification(settings: "MetadataSettings", endpoint: str) -> str:
    """One line saying how the certificate of an endpoint was verified, for display."""
    if not settings.verify_tls:
        return "Certificate not verified (verification is turned off)."
    source = describe_ca(settings, endpoint)
    if source:
        return f"Certificate verified with the CA certificate from {source}."
    return "Certificate verified with the CA certificates trusted by this machine."


def prompt_ca_or_skip(settings: "MetadataSettings", endpoint: str, error: Exception) -> bool:
    """
    Interactive: the certificate of an endpoint could not be verified, also not with the secrets of
    the deployment. Ask for the path of its CA certificate, and when there is none, whether to
    continue without verification. Returns True when the request should be tried again.
    """
    label = _ENDPOINT_LABELS[endpoint]
    setting = _CA_SETTING[endpoint]

    note = ""
    secrets = settings.cluster_ca_secrets.get(endpoint)
    if secrets:
        note = f"The CA certificate in the secret '{secrets}' of the deployment did not verify it.\n\n"
    print()
    print(Panel(
        f"{error}\n\n{note}"
        f"This is expected when the {label} uses a self-signed certificate or a private CA.\n\n"
        f"[bold yellow]Next step:[/bold yellow] enter the path to the CA certificate of the {label} "
        "(a PEM file) so the certificate can be verified.\n"
        "Leave it empty if you do not have it. You will then be asked whether to continue without "
        "verifying the certificate.",
        title="[bold yellow]⚠ TLS certificate not trusted[/bold yellow]",
        border_style="yellow", padding=(1, 2)))
    print()
    ca_path = handle_cancelled_prompt(
        questionary.text(f"Enter the path to the {label} CA certificate (leave empty to skip):",
                         validate=_validate_optional_file, style=_PROMPT_STYLE).ask(),
        "Metadata configuration cancelled by user").strip()
    if ca_path:
        setattr(settings, setting, os.path.expanduser(ca_path))
        settings.cluster_ca_secrets.pop(endpoint, None)
        return True

    print()
    skip = handle_cancelled_prompt(
        questionary.confirm(f"Continue without verifying the {label} certificate?", default=False,
                            style=_PROMPT_STYLE).ask(),
        "Metadata configuration cancelled by user")
    if not skip:
        return False
    settings.verify_tls = False
    return True


def _verify_issuer_with_tls_recovery(settings: "MetadataSettings") -> Optional[str]:
    """
    verify_issuer(), and when the certificate of the identity provider is not trusted, try the CA
    certificate in the secrets of the deployment, then ask for the CA certificate file, and finally
    offer to continue without verification. Raises DiscoveryError when the URL does not work, and
    TlsVerificationError when the TLS problem is not resolved.
    """
    while True:
        try:
            return verify_issuer(settings)
        except TlsVerificationError as e:
            if use_cluster_ca(settings, ENDPOINT_IDP):
                continue
            if not prompt_ca_or_skip(settings, ENDPOINT_IDP, e):
                raise


def prompt_verified_issuer(settings: "MetadataSettings", verify: bool = True) -> None:
    """
    Ask for the issuer URL and check it straight away, asking again until it works, so a typo
    is reported before the rest of the questions. Updates settings in place.
    """
    while True:
        settings.issuer_url = prompt_issuer_url(default=settings.issuer_url)
        if not verify:
            return
        settings.token_endpoint = ""
        print()
        print("Checking the issuer URL...")
        try:
            warning = _verify_issuer_with_tls_recovery(settings)
        except (DiscoveryError, TlsVerificationError) as e:
            print()
            print(Panel.fit(f"❌ {e}\n\nEnter the issuer URL again.", style="bold red"))
            continue
        if warning:
            print(f"[yellow]⚠ {warning}[/yellow]")
        print(f"[green]✓ Issuer URL verified: {settings.issuer_url}[/green]")
        print(f"  {describe_verification(settings, ENDPOINT_IDP)}")
        return


def verify_service(settings: MetadataSettings) -> Optional[str]:
    """
    Check the certificate of the Reasoning Service before any credentials are asked for.

    A plain GET of the service URL is sent, without a token or credentials. Any HTTP status
    (even 401 or 404) means the certificate was accepted. Raises TlsVerificationError when it is
    not trusted. Returns a warning when the service cannot be reached at all (the certificate
    could not be checked, which is not a TLS problem), and None otherwise.
    """
    url = settings.service_url.rstrip("/")
    logger.info(f"Checking the Reasoning Service certificate: {url}")
    _quiet_insecure_warnings(settings)
    try:
        requests.get(url, verify=_service_verify(settings), timeout=TOKEN_TIMEOUT_SECONDS)
    except requests.exceptions.SSLError as e:
        raise TlsVerificationError(
            f"TLS certificate verification failed for the Reasoning Service ({url})",
            ENDPOINT_SERVICE) from e
    except requests.exceptions.RequestException as e:
        message = f"Could not reach the Reasoning Service at {url} to check its certificate: {e}"
        logger.info(message)
        return message
    return None


def _verify_service_with_tls_recovery(settings: MetadataSettings) -> Optional[str]:
    """
    verify_service(), and when the certificate is not trusted, try the CA certificate in the
    secrets of the deployment, then ask for the CA certificate file, and finally offer to continue
    without verification. Raises TlsVerificationError when the TLS problem is not resolved.
    """
    while True:
        try:
            return verify_service(settings)
        except TlsVerificationError as e:
            if use_cluster_ca(settings, ENDPOINT_SERVICE):
                continue
            if not prompt_ca_or_skip(settings, ENDPOINT_SERVICE, e):
                raise


def prompt_verified_service(settings: MetadataSettings) -> None:
    """
    Check the Reasoning Service certificate right after the identity provider, so a TLS problem
    is solved before the credentials are asked for. Raises TlsVerificationError when it is not resolved.
    """
    print()
    print("Checking the Reasoning Service certificate...")
    warning = _verify_service_with_tls_recovery(settings)
    if warning:
        print(f"[yellow]⚠ {warning}[/yellow]")
        print("  The certificate will be checked again when the metadata is configured.")
        return
    print(f"[green]✓ Reasoning Service certificate verified: {settings.service_url}[/green]")
    print(f"  {describe_verification(settings, ENDPOINT_SERVICE)}")


def prompt_settings(namespace: str, service_url: Optional[str], verify_issuer_url: bool = True,
                    kube=None) -> MetadataSettings:
    """
    Interactively collect the values that cannot be discovered.

    The issuer URL is checked as soon as it is entered unless verify_issuer_url is False
    (dry run, which must not send any request).
    """
    _panel(OBJECT_STORE_HELP)
    object_stores = parse_object_stores(handle_cancelled_prompt(
        questionary.text(
            "Enter the object store symbolic name(s):",
            validate=_validate_object_stores, style=_PROMPT_STYLE).ask(),
        "Metadata configuration cancelled by user"))

    if not service_url:
        _panel(REASONING_SERVICE_HELP)
        service_url = handle_cancelled_prompt(
            questionary.text(
                "Enter the Reasoning Service URL:",
                validate=_validate_http_url, style=_PROMPT_STYLE).ask(),
            "Metadata configuration cancelled by user").strip()

    def text(message):
        return handle_cancelled_prompt(
            questionary.text(message, validate=_validate_required, style=_PROMPT_STYLE).ask(),
            "Metadata configuration cancelled by user").strip()

    def secret(message):
        return handle_cancelled_prompt(
            questionary.password(message, validate=_validate_required, style=_PROMPT_STYLE).ask(),
            "Metadata configuration cancelled by user")

    settings = MetadataSettings(
        namespace=namespace, object_stores=object_stores, issuer_url="", client_id="", username="",
        service_url=service_url.rstrip("/"), kube=kube)

    prompt_verified_issuer(settings, verify=verify_issuer_url)
    if verify_issuer_url:
        prompt_verified_service(settings)

    _panel(CREDENTIALS_HELP)
    settings.client_id = text("Enter the client ID:")
    print()
    settings.client_secret = secret("Enter the client secret:")
    print()
    settings.username = text("Enter the username:")
    print()
    settings.password = secret("Enter the password:")
    print()
    _panel(SCOPES_HELP)
    settings.scopes = handle_cancelled_prompt(
        questionary.text("Enter the OAuth scopes (leave empty to skip):", style=_PROMPT_STYLE).ask(),
        "Metadata configuration cancelled by user").strip()

    return settings


# ---------------------------------------------------------------------------
# REST calls
# ---------------------------------------------------------------------------

def _short(text: str, limit: int = 300) -> str:
    text = (text or "").strip().replace("\n", " ")
    return text if len(text) <= limit else text[:limit] + "..."


def _quiet_insecure_warnings(settings: MetadataSettings) -> None:
    if not settings.verify_tls:
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


def _idp_verify(settings: MetadataSettings):
    """The `verify` argument for requests to the identity provider."""
    if not settings.verify_tls:
        return False
    return settings.idp_ca_cert or True


def _service_verify(settings: MetadataSettings):
    """The `verify` argument for requests to the Reasoning Service. It has its own CA, not the IdP's."""
    if not settings.verify_tls:
        return False
    return settings.service_ca_cert or True


def _fetch_discovery_document(settings: MetadataSettings) -> dict:
    """
    Read <issuer>/.well-known/openid-configuration and return it.

    Raises DiscoveryError when the document cannot be read or has no usable token_endpoint,
    and TlsVerificationError when the certificate of the identity provider is not trusted.
    """
    discovery_url = f"{settings.issuer_url.rstrip('/')}{DISCOVERY_PATH}"
    logger.info(f"Reading OIDC discovery document from {discovery_url}")
    _quiet_insecure_warnings(settings)
    hint = ("The issuer URL is probably wrong. Check it for typos, for example a missing /realms/<realm> "
            "(Keycloak) or /v2.0 (Entra ID). If the provider does not support discovery, "
            "set the token endpoint manually (TOKEN_ENDPOINT in the silent configuration file).")

    try:
        response = requests.get(discovery_url, verify=_idp_verify(settings), timeout=TOKEN_TIMEOUT_SECONDS)
    except requests.exceptions.SSLError as e:
        raise TlsVerificationError(
            f"TLS certificate verification failed for the identity provider ({discovery_url})",
            ENDPOINT_IDP) from e
    except requests.exceptions.RequestException as e:
        raise DiscoveryError(f"Could not reach the identity provider at {discovery_url}: {e}. {hint}") from e

    if response.status_code != 200:
        raise DiscoveryError(
            f"The OIDC discovery document is not available (HTTP {response.status_code}) at {discovery_url}. {hint}")

    try:
        document = response.json()
    except ValueError:
        document = None
    endpoint = document.get("token_endpoint") if isinstance(document, dict) else None
    if not isinstance(endpoint, str) or not endpoint.startswith(("http://", "https://")):
        raise DiscoveryError(f"The OIDC discovery document at {discovery_url} has no token_endpoint. {hint}")

    return document


def discover_token_endpoint(settings: MetadataSettings) -> str:
    """
    Return the token endpoint of the identity provider.

    A configured token endpoint is used as is. Otherwise it is read from
    <issuer>/.well-known/openid-configuration and remembered on the settings.
    """
    if settings.token_endpoint:
        return settings.token_endpoint

    endpoint = _fetch_discovery_document(settings)["token_endpoint"]
    logger.info(f"Discovered token endpoint: {endpoint}")
    settings.token_endpoint = endpoint
    return endpoint


def verify_issuer(settings: MetadataSettings) -> Optional[str]:
    """
    Check the issuer URL right away by reading its OIDC discovery document.

    Raises DiscoveryError (the URL is wrong or the provider has no discovery) or
    TlsVerificationError. On success the token endpoint is remembered on the settings.

    When the provider reports a different issuer than the one that was entered (for example
    Entra ID v1 vs v2), the reported value replaces the entered one and a warning is returned,
    because that value is what appears in the iss claim of the tokens. Returns None otherwise.
    A trailing slash is ignored in the comparison.
    """
    settings.issuer_url = settings.issuer_url.strip().rstrip("/")
    if settings.token_endpoint:
        # The token endpoint was set manually, for a provider without discovery
        return None

    document = _fetch_discovery_document(settings)
    settings.token_endpoint = document["token_endpoint"]
    logger.info(f"OIDC discovery succeeded, token endpoint: {settings.token_endpoint}")

    reported = document.get("issuer")
    if isinstance(reported, str) and reported.strip().rstrip("/") != settings.issuer_url:
        entered = settings.issuer_url
        settings.issuer_url = reported.strip().rstrip("/")
        warning = (f"The identity provider reports its issuer as '{settings.issuer_url}', which differs from "
                   f"the URL you entered ('{entered}'). Using the reported value. "
                   "(For Entra ID this usually means v1 vs v2 endpoints.)")
        logger.info(warning)
        return warning
    return None


def fetch_token(settings: MetadataSettings) -> str:
    """Obtain a Bearer token from the OIDC identity provider with the password grant."""
    token_url = discover_token_endpoint(settings)
    logger.info(f"Requesting token from {token_url}")
    _quiet_insecure_warnings(settings)

    form = {"grant_type": "password", "client_id": settings.client_id,
            "client_secret": settings.client_secret, "username": settings.username,
            "password": settings.password}
    # The scope is optional: Keycloak uses the default scopes of the client when none is sent,
    # while Entra ID, Okta and ADFS usually need one.
    if settings.scopes:
        form["scope"] = settings.scopes

    try:
        response = requests.post(
            token_url,
            data=form,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            verify=_idp_verify(settings), timeout=TOKEN_TIMEOUT_SECONDS)
    except requests.exceptions.SSLError as e:
        raise TlsVerificationError(
            f"TLS certificate verification failed for the identity provider ({token_url})",
            ENDPOINT_IDP) from e
    except requests.exceptions.RequestException as e:
        raise PostDeployError(f"Could not reach the identity provider at {token_url}: {e}") from e

    if response.status_code != 200:
        raise PostDeployError(
            f"The identity provider rejected the token request (HTTP {response.status_code}): "
            f"{_short(response.text)}")

    try:
        token = response.json().get("access_token")
    except ValueError:
        token = None
    if not token:
        raise PostDeployError(
            "The identity provider responded without an access token. Check the client settings. "
            "Some identity providers (Entra ID, Okta, ADFS) need scopes to be set.")

    logger.info("Token obtained")
    return token


def create_metadata(settings: MetadataSettings, object_store: str) -> MetadataResult:
    """
    Get a fresh token and call POST /metadata/{object_store}/create.

    A new token is requested for every object store so a long run cannot outlive it.
    Returns a failed result for HTTP and connection problems; raises TlsVerificationError
    so the caller can decide whether to retry without certificate verification.
    """
    token = fetch_token(settings)

    url = f"{settings.service_url.rstrip('/')}/metadata/{object_store}/create"
    logger.info(f"Creating metadata for object store '{object_store}': {url}")
    headers = {"accept": "*/*", "Authorization": f"Bearer {token}"}
    if settings.tenant_id:
        headers["CS-Tenant-Id"] = settings.tenant_id
    _quiet_insecure_warnings(settings)

    try:
        response = requests.post(url, headers=headers, data="", verify=_service_verify(settings),
                                 timeout=METADATA_TIMEOUT_SECONDS)
    except requests.exceptions.SSLError as e:
        raise TlsVerificationError(
            f"TLS certificate verification failed for the Reasoning Service ({url})", ENDPOINT_SERVICE) from e
    except requests.exceptions.RequestException as e:
        logger.info(f"Request for object store '{object_store}' failed: {e}")
        return MetadataResult(object_store, False, f"Could not reach the Reasoning Service: {e}")

    if 200 <= response.status_code < 300:
        logger.info(f"Object store '{object_store}' configured (HTTP {response.status_code})")
        return MetadataResult(object_store, True, "Metadata configured")

    hint = _STATUS_HINTS.get(response.status_code, "")
    detail = f"HTTP {response.status_code}. {hint}".strip()
    body = _short(response.text)
    if body:
        detail += f" Response: {body}"
    logger.info(f"Object store '{object_store}' failed: {detail}")
    return MetadataResult(object_store, False, detail)
