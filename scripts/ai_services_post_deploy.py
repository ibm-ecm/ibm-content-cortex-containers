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

import logging
import os
import sys

import questionary
import toml
import typer
from questionary import Style
from rich import print
from rich.console import Console
from rich.logging import RichHandler
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from typing_extensions import Annotated

from helper_scripts.gather import gather as g
from helper_scripts.gather import silent_gather as sg
from helper_scripts.postdeploy import metadata as md
from helper_scripts.utilities import kubernetes_utilites as k
from helper_scripts.utilities.config_models import validate_postdeploy_config
from helper_scripts.utilities.interface import (
    clear,
    display_issues,
    display_config_validation_errors, display_prereq_validation_table,
    display_toml_syntax_error)
from helper_scripts.utilities.questionary_utils import handle_cancelled_prompt
from helper_scripts.utilities.utilities import prereq_checks

from helper_scripts.utilities.product_version import read_product_version

__version__ = read_product_version()

app = typer.Typer()

state = {
    "verbose": False,
    "silent": False,
    "logger": logging,
    "dryrun": False
}

console = Console(record=True)


def setup_logger(file_log_level):
    # Create a logger object
    logger = logging.getLogger()
    logger.setLevel(file_log_level)

    # Setup console logger
    shell_handler = RichHandler(show_time=False, show_path=False)
    shell_handler.setLevel(logging.WARNING)
    formatter_rich = logging.Formatter("%(message)s")
    shell_handler.setFormatter(formatter_rich)

    # Setup file logger
    file_handler = logging.FileHandler("ai_services_post_deploy.log")
    file_handler.setLevel(file_log_level)
    formatter_file = logging.Formatter(
        "%(asctime)s - %(levelname)s - %(message)-100s - %(filename)s:%(lineno)d", "%Y-%m-%d %H:%M:%S")
    file_handler.setFormatter(formatter_file)

    # Add handlers to the logger
    logger.addHandler(shell_handler)
    logger.addHandler(file_handler)

    return logger


def version_callback(value: bool):
    if value:
        print(f"IBM Content Cortex AI Services Post Deploy CLI: {__version__}")
        raise typer.Exit()


def display_mode_version(mode: str, description: str):
    """
    Display the mode and version of the script with active flags.

    Args:
        mode: The operation mode (e.g., "Object Store Metadata")
        description: Description of what the script does
    """
    clear(console)
    print()

    header_table = Table.grid(padding=(0, 2))
    header_table.add_column(style="cyan", justify="left")
    header_table.add_column(style="white", justify="left")

    header_table.add_row("Version:", f"[bold green]{__version__}[/bold green]")
    header_table.add_row("Mode:", f"[bold yellow]{mode}[/bold yellow]")
    header_table.add_row("", f"[dim]{description}[/dim]")

    active_flags = []
    if state["silent"]:
        active_flags.append("🤫 Silent Mode")
    if state["verbose"]:
        active_flags.append("📢 Verbose Logging")
    if state["dryrun"]:
        active_flags.append("🧪 Dry Run Mode")

    if active_flags:
        header_table.add_row("", "")
        for flag in active_flags:
            header_table.add_row("", f"[bold magenta]{flag}[/bold magenta]")

    print(Panel(
        header_table,
        title="[bold white]📦 IBM Content Cortex AI Services Post Deploy CLI[/bold white]",
        border_style="bright_blue",
        padding=(1, 2),
        expand=False
    ))
    print()


def display_metadata_prerequisites_note():
    """Tell the user what must be true before the metadata is configured."""
    note = Text()
    note.append("This mode will:\n\n", style="bold white")
    note.append("  ✓ ", style="bold green")
    note.append("Create the AI Services metadata (property templates, classes and\n"
                "    document lifecycle policies) in each object store you choose\n", style="white")
    note.append("  ✓ ", style="bold green")
    note.append("Skip anything that already exists, so it is safe to run again\n\n", style="white")
    note.append("Before you continue, make sure:\n\n", style="bold white")
    note.append("  ⚠️  ", style="bold yellow")
    note.append("The AI Services deployment is running and the Reasoning Service is Ready\n", style="yellow")
    note.append("  ⚠️  ", style="bold yellow")
    note.append("The object store(s) already exist\n", style="yellow")
    note.append("  ⚠️  ", style="bold yellow")
    note.append("You have an OIDC client that allows the password grant, and a user\n"
                "      with permission to create metadata in the object store(s)\n", style="yellow")

    print(Panel(
        note,
        title="[bold white]🧩 Object Store Metadata[/bold white]",
        border_style="cyan",
        padding=(1, 2)
    ))
    print()


def load_silent_config(silent_path: str):
    """Load and validate silent_install_aiservicespostdeploy.toml. Exits with code 1 if it is not usable."""
    state["logger"].info(f"Validating silent AI Services post deploy configuration: {silent_path}")
    try:
        with open(silent_path, 'r') as _f:
            _config_dict = toml.load(_f)
        _success, _config, _validation_errors = validate_postdeploy_config(_config_dict)
        if not _success:
            print(display_config_validation_errors(_validation_errors, silent_path))
            raise typer.Exit(code=1)
        state["logger"].info("✓ Configuration validated successfully")
        return _config
    except FileNotFoundError:
        print(Panel.fit(f"❌ Configuration file not found: {silent_path}", style="bold red"))
        raise typer.Exit(code=1)
    except typer.Exit:
        raise
    except toml.TomlDecodeError as _e:
        print(display_toml_syntax_error(_e, silent_path))
        raise typer.Exit(code=1)
    except Exception as _e:
        state["logger"].error(f"Unexpected error loading configuration: {str(_e)}")
        print(Panel.fit(f"❌ Unexpected error: {str(_e)}", style="bold red"))
        raise typer.Exit(code=1)


def display_metadata_plan(settings: md.MetadataSettings):
    """Show what is about to happen. Secrets are never displayed."""
    table = Table(show_header=False, box=None, padding=(0, 2))
    table.add_column(style="bold cyan")
    table.add_column(style="white")

    table.add_row("Namespace", settings.namespace)
    table.add_row("Reasoning Service", settings.service_url)
    table.add_row("Object store(s)", ", ".join(settings.object_stores))
    table.add_row("OIDC issuer", f"{settings.issuer_url} (client: {settings.client_id})")
    if settings.token_endpoint:
        table.add_row("Token endpoint", settings.token_endpoint)
    table.add_row("Scopes", settings.scopes or "[dim]none (the client's default scopes)[/dim]")
    if settings.idp_ca_cert:
        table.add_row("IdP CA certificate", md.describe_ca(settings, md.ENDPOINT_IDP))
    if settings.service_ca_cert:
        table.add_row("Reasoning Service CA certificate", md.describe_ca(settings, md.ENDPOINT_SERVICE))
    table.add_row("User", settings.username)
    if settings.tenant_id:
        table.add_row("CS-Tenant-Id", settings.tenant_id)
    table.add_row("TLS verification", "on" if settings.verify_tls else "[yellow]off[/yellow]")

    print(Panel(
        table,
        title="[bold white]Metadata configuration[/bold white]",
        border_style="cyan",
        padding=(1, 2),
        expand=False
    ))
    print()


def silent_tls_hint(endpoint: str, used_cluster_ca: bool) -> str:
    """What to do in silent mode when a certificate cannot be verified."""
    key = md.CA_CONFIG_KEY.get(endpoint, md.CA_CONFIG_KEY[md.ENDPOINT_SERVICE])
    tried = ("The CA certificate in the secrets of the deployment did not verify it. "
             if used_cluster_ca else "No CA certificate was found in the secrets of the deployment. ")
    return (f"{tried}Set {key} to the CA certificate file, or set VERIFY_TLS = false, in "
            "silent_config/silent_install_aiservicespostdeploy.toml.")


def verify_silent_issuer(settings: md.MetadataSettings):
    """Silent mode: check ISSUER_URL before anything else and exit with code 1 when it does not work."""
    state["logger"].info(f"Checking the OIDC issuer URL: {settings.issuer_url}")
    while True:
        try:
            warning = md.verify_issuer(settings)
            break
        except md.TlsVerificationError as e:
            state["logger"].info(str(e))
            # Silent mode never prompts: try the CA certificate of the deployment once, then give up
            if md.use_cluster_ca(settings, md.ENDPOINT_IDP):
                continue
            print(Panel.fit(
                f"❌ {e}\n\n{silent_tls_hint(md.ENDPOINT_IDP, md.ENDPOINT_IDP in settings.cluster_ca_secrets)}",
                style="bold red"))
            raise typer.Exit(code=1)
        except md.DiscoveryError as e:
            state["logger"].info(str(e))
            print(Panel.fit(f"❌ ISSUER_URL does not work.\n\n{e}", style="bold red"))
            raise typer.Exit(code=1)
    if warning:
        print(f"[yellow]{warning}[/yellow]")


def verify_silent_service(settings: md.MetadataSettings):
    """Silent mode: check the Reasoning Service certificate before any token is requested."""
    state["logger"].info(f"Checking the Reasoning Service certificate: {settings.service_url}")
    while True:
        try:
            warning = md.verify_service(settings)
            break
        except md.TlsVerificationError as e:
            state["logger"].info(str(e))
            # Silent mode never prompts: try the CA certificate of the deployment once, then give up
            if md.use_cluster_ca(settings, md.ENDPOINT_SERVICE):
                continue
            print(Panel.fit(
                f"❌ {e}\n\n{silent_tls_hint(md.ENDPOINT_SERVICE, md.ENDPOINT_SERVICE in settings.cluster_ca_secrets)}",
                style="bold red"))
            raise typer.Exit(code=1)
    if warning:
        print(f"[yellow]⚠ {warning}[/yellow]")
        return
    state["logger"].info(md.describe_verification(settings, md.ENDPOINT_SERVICE))


def run_metadata(settings: md.MetadataSettings):
    """Configure the metadata for every object store and return one result per object store."""
    results = []
    for object_store in settings.object_stores:
        while True:
            try:
                results.append(md.create_metadata(settings, object_store))
                break
            except md.TlsVerificationError as e:
                state["logger"].info(str(e))
                endpoint = e.endpoint or md.ENDPOINT_SERVICE
                # 1. The CA certificate in the secrets of the deployment, 2. a file the user supplies
                if md.use_cluster_ca(settings, endpoint):
                    continue
                if not state["silent"] and md.prompt_ca_or_skip(settings, endpoint, e):
                    continue
                if state["silent"]:
                    hint = silent_tls_hint(endpoint, endpoint in settings.cluster_ca_secrets)
                else:
                    hint = "Run again and supply the CA certificate, or choose to skip verification."
                results.append(md.MetadataResult(object_store, False, f"{e}. {hint}"))
                break
            except md.PostDeployError as e:
                # Token problems affect every object store, so stop instead of repeating the same failure
                state["logger"].info(str(e))
                results.append(md.MetadataResult(object_store, False, str(e)))
                remaining = settings.object_stores[len(results):]
                results.extend(md.MetadataResult(name, False, "Not attempted") for name in remaining)
                return results
    return results


def display_metadata_results(results):
    table = Table(
        title="Object Store Metadata Results", show_header=True, header_style="bold cyan",
        border_style="cyan", title_style="bold cyan", expand=False)
    table.add_column("Object store", style="cyan", no_wrap=True)
    table.add_column("Result", no_wrap=True)
    table.add_column("Details", style="white")
    for result in results:
        status = "[bold green]✓ Configured[/bold green]" if result.ok else "[bold red]✗ Failed[/bold red]"
        table.add_row(result.object_store, status, result.detail)
    print()
    print(table)
    print()


@app.command()
def metadata(
        silent: Annotated[bool, typer.Option(
            "--silent", help="Enable Silent Install (no prompts).",
            rich_help_panel="Customization and Utils")] = False):
    """
    Configure the AI Services metadata in one or more FileNet object stores.

    Calls the Reasoning Service REST API, authenticating with a token from your OIDC identity provider.
    Existing artifacts are skipped, so the command can be repeated safely.
    """
    state["silent"] = state["silent"] or silent

    display_mode_version("Object Store Metadata",
                         "Configure the AI Services metadata in your FileNet object stores")
    if not state["silent"]:
        display_metadata_prerequisites_note()

    log_msg = "Version: " + __version__ + "\nMode: Object Store Metadata"
    if state["silent"]:
        log_msg += "\n\nSilent Mode is enabled"
    if state["verbose"]:
        log_msg += "\nVerbose Logging is enabled"
    if state["dryrun"]:
        log_msg += "\nDry Run Mode is enabled"
    state["logger"].info(f"Script details: \n{log_msg}")

    # A cluster connection is needed to validate the namespace and to find the Reasoning Service route
    checks = ["connection"]
    state["logger"].info("Checking prerequisites")
    missing_tools, results, files = prereq_checks(logger=state["logger"], prereqs=checks)

    if len(missing_tools) > 0 or len(files) > 0:
        layout = display_issues(tools=missing_tools, descriptors=files)
        print(layout)
        state["logger"].info("All prerequisites did not pass.")
        exit(1)
    else:
        state["logger"].info("All prerequisites passed.")
        display_prereq_validation_table(results)

    configured_service_url = None
    if state["silent"]:
        state["logger"].info("Executing in silent mode.")
        silent_path = os.path.join("silent_config", "silent_install_aiservicespostdeploy.toml")
        config = load_silent_config(silent_path)

        setup = sg.SilentGatherOptions(state["logger"], silent_path, script_type="ai_services_post_deploy")
        setup.silent_namespace()
        configured_service_url = config.REASONING_SERVICE_URL or None
    else:
        setup = g.GatherOptions(state["logger"], console, script_type="ai_services_post_deploy")
        setup.collect_namespace()
        config = None

    namespace = setup.namespace

    # Prefer the URL from the silent config; otherwise read it from the cluster
    kube = k.KubernetesUtilities(state["logger"])
    service_url = configured_service_url or md.discover_service_url(kube, namespace)

    if state["silent"]:
        if not service_url:
            print(Panel.fit(
                f"❌ The Route '{md.REASONING_SERVICE_ROUTE}' was not found in namespace '{namespace}'.\n"
                "Check that AI Services is deployed with the Reasoning Service enabled, or set\n"
                "REASONING_SERVICE_URL in silent_config/silent_install_aiservicespostdeploy.toml.",
                style="bold red"))
            raise typer.Exit(code=1)
        settings = md.MetadataSettings.from_config(config, namespace, service_url)
        settings.kube = kube
        if not state["dryrun"]:
            verify_silent_issuer(settings)
            verify_silent_service(settings)
    else:
        # The issuer URL and the Reasoning Service certificate are checked as soon as possible,
        # before the credentials are asked for, except in a dry run, which sends nothing
        try:
            settings = md.prompt_settings(namespace, service_url, verify_issuer_url=not state["dryrun"], kube=kube)
        except md.TlsVerificationError as e:
            state["logger"].info(str(e))
            print()
            print(Panel.fit(
                f"❌ {e}\n\nRun the command again and supply the CA certificate of the Reasoning Service, "
                "or choose to continue without verifying the certificate.",
                style="bold red"))
            raise typer.Exit(code=1)

    display_metadata_plan(settings)

    if state["dryrun"]:
        state["logger"].info("Dry run - no requests were sent.")
        print(Panel.fit("[yellow]Dry run: no requests were sent to the identity provider or the Reasoning Service.[/yellow]",
                        border_style="yellow"))
        raise typer.Exit()

    if not state["silent"]:
        proceed = questionary.confirm(
            "Configure the metadata with these settings?", default=True,
            style=Style([('qmark', 'fg:cyan bold'), ('question', 'bold'), ('answer', 'fg:cyan bold')])).ask()
        if not handle_cancelled_prompt(proceed, "Metadata configuration cancelled by user"):
            print("[yellow]Metadata configuration cancelled.[/yellow]")
            raise typer.Exit()

    metadata_results = run_metadata(settings)
    display_metadata_results(metadata_results)

    failed = [r for r in metadata_results if not r.ok]
    if failed:
        state["logger"].info(f"Metadata configuration failed for: {', '.join(r.object_store for r in failed)}")
        print(Panel.fit(
            f"[bold red]Metadata configuration failed for {len(failed)} of {len(metadata_results)} "
            f"object store(s).[/bold red]\n\n"
            "Fix the problem and run the command again. Object stores that succeeded are skipped safely.\n"
            "See ai_services_post_deploy.log for details (run with --verbose for more).",
            border_style="red"))
        raise typer.Exit(code=1)

    state["logger"].info("Metadata configured for all object stores")
    print(Panel.fit("[bold green]Metadata configured for all object stores.[/bold green]", border_style="green"))
    if state["silent"]:
        print("[yellow]Reminder: remove the client secret and password from "
              "silent_config/silent_install_aiservicespostdeploy.toml.[/yellow]")
    print()


@app.callback(invoke_without_command=True)
def main(ctx: typer.Context,
         version: Annotated[bool, typer.Option(
             "--version", help="Show version and exit.",
             callback=version_callback, is_eager=True)] = False,
         silent: Annotated[bool, typer.Option(
             help="Enable Silent Install (no prompts).",
             rich_help_panel="Customization and Utils")] = False,
         verbose: Annotated[bool, typer.Option(
             help="Enable verbose logging.",
             rich_help_panel="Customization and Utils")] = False,
         dryrun: Annotated[bool, typer.Option(
             help="Show what would happen without sending any request",
             rich_help_panel="Customization and Utils")] = False):
    """
    IBM Content Cortex AI Services Post Deploy CLI.

    Steps to run after the IBM Content Cortex AI Services deployment is up.
    """
    # Support both `--silent metadata` and `metadata --silent`
    silent = silent or "--silent" in sys.argv[1:]

    if verbose:
        state["verbose"] = True
        FILE_LOG_LEVEL = logging.DEBUG
    else:
        FILE_LOG_LEVEL = logging.INFO

    state["logger"] = setup_logger(FILE_LOG_LEVEL)

    if silent:
        state["silent"] = True

    if dryrun:
        state["dryrun"] = True

    if ctx.invoked_subcommand is None:
        print(ctx.get_help())
        raise typer.Exit()


if __name__ == "__main__":
    app()
