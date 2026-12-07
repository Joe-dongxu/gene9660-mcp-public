"""Execution checks are independent from natural-language model decisions."""
from typing import NoReturn


class BackendUnavailable(RuntimeError):
    code = "BACKEND_NOT_IMPLEMENTED"


class OperationDisabled(RuntimeError):
    code = "OPERATION_DISABLED"


def require_backend(operation: str) -> NoReturn:
    raise BackendUnavailable(f"{operation}: this backend does not implement the operation")


def require_hardware(settings: dict, *, confirmed: bool = False, launch: bool = False) -> None:
    if not settings["hardware_enabled"]:
        raise OperationDisabled("Physical device operations are disabled in configs/local.json")
    if confirmed is not True:
        raise OperationDisabled("This device operation requires explicit confirmation in its tool arguments")
    if launch and not settings["xml_launch_enabled"]:
        raise OperationDisabled("Launching the vendor software is disabled")
