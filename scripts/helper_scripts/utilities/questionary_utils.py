###############################################################################
#
# Licensed Materials - Property of IBM
#
# (C) Copyright IBM Corp. 2024. All Rights Reserved.
#
# US Government Users Restricted Rights - Use, duplication or
# disclosure restricted by GSA ADP Schedule Contract with IBM Corp.
#
###############################################################################
"""
Questionary Utilities

This module provides utility functions for handling questionary prompts
with proper cancellation handling.
"""

import sys
from typing import Any, Optional

import questionary
from questionary import Style
from rich import print
from rich.panel import Panel


def handle_cancelled_prompt(result: Any, exit_message: str = "Operation cancelled by user") -> Any:
    """
    Handle the result of a questionary prompt, exiting gracefully if cancelled.
    
    When a user cancels a questionary prompt (Ctrl+C or ESC), the .ask() method
    returns None. This function checks for None and exits the script with a
    user-friendly message.
    
    Args:
        result: The result from questionary.ask()
        exit_message: Custom message to display on cancellation
        
    Returns:
        The result if not None
        
    Exits:
        Exits with code 0 if result is None (user cancelled)
    """
    if result is None:
        print()
        print(Panel.fit(
            f"[yellow]{exit_message}[/yellow]",
            border_style="yellow"
        ))
        print()
        sys.exit(0)
    return result


def safe_questionary_prompt(prompt_func, exit_message: str = "Operation cancelled by user", **kwargs) -> Any:
    """
    Safely execute a questionary prompt with automatic cancellation handling.
    
    This is a wrapper function that executes a questionary prompt and automatically
    handles cancellation (None result) by exiting gracefully.
    
    Args:
        prompt_func: A questionary prompt function (e.g., questionary.confirm)
        exit_message: Custom message to display on cancellation
        **kwargs: Arguments to pass to the prompt function
        
    Returns:
        The result from the prompt if not cancelled
        
    Exits:
        Exits with code 0 if user cancels (result is None)
        
    Example:
        >>> result = safe_questionary_prompt(
        ...     questionary.confirm,
        ...     "Do you want to continue?",
        ...     default=True
        ... )
    """
    try:
        result = prompt_func(**kwargs).ask()
        return handle_cancelled_prompt(result, exit_message)
    except KeyboardInterrupt:
        # Handle Ctrl+C explicitly
        print()
        print(Panel.fit(
            f"[yellow]{exit_message}[/yellow]",
            border_style="yellow"
        ))
        print()
        sys.exit(0)
    except Exception as e:
        # Handle any other exceptions
        print()
        print(Panel.fit(
            f"[red]Error during prompt: {str(e)}[/red]",
            border_style="red"
        ))
        print()
        sys.exit(1)

def prompt_flatten_path(question: str = "How do you want to copy the image paths?") -> bool:
    """
    Ask whether to flatten the image path or keep the source path when images
    are copied to the private registry. Returns False to keep the path (default),
    True to flatten.

    Shared by load_images.py (which copies the images) and deploy_operator.py
    (which must reference the images using the same layout).
    """
    print()
    print(Panel(
        "Choose how image paths are created in your private registry.\n"
        "Example source image:\n"
        "  cp.icr.io/cp/cp4a/fncm/cpe:<Image_tag_or_image_digest>\n"
        "Example private registry (PRIVATE_REGISTRY_URL):\n"
        "  registry.example.com:5000/myteam\n\n"
        "  [bold]Keep path[/bold]  The source path is preserved after your registry\n"
        "  URL (only the source host cp.icr.io is dropped):\n"
        "  registry.example.com:5000/myteam/cp/cp4a/fncm/cpe:<Image_tag_or_image_digest>\n\n"
        "  [bold]Flatten[/bold]  Only the image name is kept; the source path\n"
        "  (cp/cp4a/fncm) is dropped:\n"
        "  registry.example.com:5000/myteam/cpe:<Image_tag_or_image_digest>\n\n"
        "[yellow]Note:[/yellow] Some image registries have limitations or restrictions on\n"
        "repository path depth or naming (for example, a limit on the number of\n"
        "path segments, or no support for nested repositories). Choose the option\n"
        "that your registry supports.",
        title="Image path option",
        border_style="cyan",
        expand=False,
    ))
    qstyle = Style([
        ('question', 'fg:cyan bold'),
        ('answer', 'fg:green bold'),
    ])
    keep_choice = "Keep path (preserve source path)"
    flatten_choice = "Flatten path (image name only)"
    try:
        answer = questionary.select(
            question,
            choices=[keep_choice, flatten_choice],
            default=keep_choice,
            style=qstyle,
        ).ask()
        if answer is None:
            sys.exit(1)
        return answer == flatten_choice
    except Exception:
        print("[yellow]⚠ Using fallback prompt[/yellow]")
        return input("Flatten the image path? (y/N): ").strip().lower() in ['y', 'yes']


# Made with Bob
