from .clone_if import CloneInterfaceCommand
from .migr_gw import MigrateGatewayCommand
from .migr_if import MigrateInterfaceCommand
from .set_if_ip import SetInterfaceIpByMacCommand, SetInterfaceIpCommand
from .set_if_type import SetInterfaceTypeCommand
from .swap_cables import SwapCableCommand
from .unset_if_mac import UnsetInterfaceMacCommand
from .zap_dev import ZapDeviceCommand
from .zap_if import ZapInterfaceCommand


# The subcommands nbsync offers, in --help order. Registration is kept
# explicit on purpose: no import scanning, so the list stays greppable.
COMMANDS = (
    # Interface commands
    CloneInterfaceCommand,
    MigrateGatewayCommand,
    MigrateInterfaceCommand,
    SetInterfaceIpCommand,
    SetInterfaceIpByMacCommand,
    SetInterfaceTypeCommand,
    UnsetInterfaceMacCommand,
    ZapInterfaceCommand,
    # Device commands
    ZapDeviceCommand,
    # Other commands
    SwapCableCommand,
)

COMMANDS_BY_NAME = {cmdcls.name: cmdcls for cmdcls in COMMANDS}
