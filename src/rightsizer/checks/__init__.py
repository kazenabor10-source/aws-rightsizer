"""Every check, by name. Names are stored with findings, so do not rename them."""

from collections.abc import Callable

from rightsizer.checks import addresses, compute, logs, volumes
from rightsizer.model import Context, Finding

CHECKS: dict[str, Callable[[Context], list[Finding]]] = {
    "ec2": compute.check,
    "ebs": volumes.check,
    "eip": addresses.check,
    "logs": logs.check,
}
