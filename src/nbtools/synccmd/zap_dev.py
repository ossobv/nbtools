from argparse import ArgumentTypeError
from ipaddress import ip_interface, ip_network
from re import compile as re_compile

from ..command import STDIN_ARG, SyncCommand, stdin_or
from ..exceptions import NotFound, PeerIsNotAPort, UnrecognisedItem
from ..ipam import network_of, vrf_id
from ..lintcmd.dev_bmcs import BMC_NAME
from ..netbox import get_device, get_interface_tree
from ..types import DeviceName, DevIface
from ..util import POINT_TO_POINT_PREFIXLEN, natsort_key
from ..work import (
    DeleteInterface, DeleteIPAddress, DeleteMacAddress, DeletePrefix,
    DeleteService, FutureDelete, ModifyDevice, ModifyInterface, named_id)

from .zap_if import current_value, plan_zap


# What a zapped device is left with, besides the name and the custom
# fields, which depend on what is there. The comments stay: they
# are the history of the machine rather than its current job. The role
# cannot be emptied, NetBox requiring one, so --role replaces it.
ZAPPED_VALUES = {
    'description': '',
    'tags': [],
    'platform': None,
    'status': 'offline',
    'tenant': None,
    'local_context_data': None,
}

# The prefix put in front of the name of a zapped device. NetBox has
# no state for a machine waiting for a new job, so the name says it.
FREE_PREFIX = 'FREE:'

# A name that already says so, also in the older spelling a machine
# freed by hand has: 'FREE (was-planned: node3.example.com)'. FREEBSD1
# is not free.
FREE_NAME = re_compile(r'FREE\b')

# The interface types that exist in software only: NetBox's
# VIRTUAL_IFACE_TYPES. A zapped machine loses these (bond0, br0,
# cilium_host, en1.100) and keeps the ports it physically has.
VIRTUAL_TYPES = ('virtual', 'bridge', 'lag')

# What a port that stays is left with, per field: its routing and its
# 802.1Q setup belong to the job the machine had. The description is
# kept, saying what the port is cabled to rather than what it is for.
ZAPPED_PORT_VALUES = {
    'mode': None,
    'tagged_vlans': [],
    'untagged_vlan': None,
    'vrf': None,
}

# What --keep-field puts in front of the name of a custom field, as
# NetBox does in a filter: ?cf_owner=alice.
CUSTOM_FIELD_PREFIX = 'cf_'

# The fields --keep-field refuses, and why. The rest of the device's
# fields zap-device does not change.
UNKEEPABLE_FIELDS = {
    'name': 'the name always says the machine is free',
    'role': 'the role changes only with --role',
}

INTERFACE = 'dcim.interface'
DEVICE = 'dcim.device'


def parse_fields(value):
    "'tenant,cf_owner' as ['tenant', 'cf_owner'], each a field we change"
    names = [word.strip() for word in value.split(',')]
    for name in names:
        if not name:
            raise ArgumentTypeError(f'{value!r}: an empty name')
        if name in UNKEEPABLE_FIELDS:
            raise ArgumentTypeError(
                f'{name}: {UNKEEPABLE_FIELDS[name]}')
        if name.startswith(CUSTOM_FIELD_PREFIX):
            if name == CUSTOM_FIELD_PREFIX:
                raise ArgumentTypeError(
                    f'{CUSTOM_FIELD_PREFIX}: a custom field needs a name')
        elif name not in ZAPPED_VALUES:
            raise ArgumentTypeError(
                f'{name}: not a field zap-device changes; choose from '
                f'{", ".join(ZAPPED_VALUES)} or '
                f'{CUSTOM_FIELD_PREFIX}<custom field>')

    return names


def free_name(name):
    "'FREE: X' for X, and the same again for a name already free"
    if FREE_NAME.match(name):
        return name

    return f'{FREE_PREFIX} {name}'


def service_device_id(service):
    """
    The id of the device a service is on, or None

    NetBox 4.3 put a service on a parent object of some type; before,
    it had a device or a virtual machine.
    """
    if hasattr(service, 'parent_object_type'):
        return (
            service.parent_object_id
            if service.parent_object_type == DEVICE else None)

    device = getattr(service, 'device', None)
    return (device.id if device is not None else None)


def service_ports(service):
    "'tcp/443' or 'udp/53,5353', the way the service listens"
    ports = ','.join(str(port) for port in service.ports)
    return f'{service.protocol.value}/{ports}'


def depth(iface, by_id):
    "How many parents an interface has on its own device"
    count = 0
    while iface.parent is not None and iface.parent.id in by_id:
        iface = by_id[iface.parent.id]
        count += 1

    return count


class ZapDeviceCommand(SyncCommand):
    """
    Free a physical machine: wipe what it is configured as and for

    In five steps, in the order they are listed and done:

    1. The services on the device go, but those that listen on BMC
       IPs only.
    2. Every IP on the device goes, but those on the BMC.
    3. The software interfaces go: bridges, bonds, VLAN interfaces and
       whatever else NetBox types as virtual, lo too. Ports, and
       the BMC, stay with their MACs; a port loses its VRF and its
       802.1Q mode and VLANs.
    4. Every switch port cabled to a port that stays, the BMC's
       excepted, is zapped the way zap-interface does it.
    5. The /31 (or /127) prefix around an IP of steps 2 and 3
       goes, provided every address in it is going too.

    Last, the device itself is cleared, the comments excepted, and
    renamed to "FREE: <name>". Last, because the name is what a run
    that failed halfway is redone by.

    Every switch port is looked at before anything is planned, so a
    cable that ends on something other than a port refuses the device
    without changing anything.
    """
    name = 'zap-device'
    help = (
        'Zap (clean/wipe) a machine and its switch ports.\n'
        '\n'
        'Deletes the services on the device, every IP on it but those '
        'on the BMC, and the '
        'software interfaces (bridges, bonds, VLANs: whatever NetBox '
        'types as virtual, lo too). A service that listens on BMC IPs '
        'only stays. The ports keep their MACs and '
        'descriptions but lose their VRF, mode and VLANs.\n'
        '\n'
        'Every switch port cabled to the machine, except the one on its '
        'BMC, is zapped as zap-interface does it. A /31 or /127 prefix '
        'around a deleted IP goes too, when no address in it remains.\n'
        '\n'
        'Last, the device is renamed to "FREE: <name>", and loses its '
        'description, tags, platform, tenant, local config context and '
        'the custom fields NetBox does not require; its status becomes '
        'offline and the comments stay. A cable that ends on anything '
        'but a port, or on a subinterface, refuses the device before '
        'anything changes.\n'
        '\n'
        '  nbsync zap-device --role=free node3.example.com node4.example.com\n'
        '  nbsync zap-device --keep-field=tenant,cf_owner node3.example.com')

    @classmethod
    def add_arguments(cls, parser):
        parser.add_argument('--role', metavar='SLUG', help=(
            'Give the device this role. NetBox requires one, so it '
            'cannot be emptied; without --role it is left as it is'))
        parser.add_argument(
            '--keep-field', action='append', type=parse_fields,
            metavar='FIELD[,FIELD...]', help=(
                'Leave this field of the device as it is: one of '
                f'{", ".join(ZAPPED_VALUES)}, or a custom field '
                f'prefixed with {CUSTOM_FIELD_PREFIX} '
                f'({CUSTOM_FIELD_PREFIX}owner). A custom field NetBox '
                'requires is left as it is anyway. Repeat it, or '
                'separate names with commas'))
        parser.add_argument(
            'device', type=stdin_or(DeviceName), nargs='+', help=(
                'The devices to zap (e.g. node3.example.com). Give '
                f'"{STDIN_ARG}" to read them from stdin instead, one '
                'per line, each zapped as it arrives -- which needs '
                '--batch, stdin being taken'))

    @classmethod
    def from_args(cls, nbapi, args):
        cmd = cls(nbapi)
        cmd.set_role(args.role)
        cmd.set_kept_fields(
            name for names in (args.keep_field or ()) for name in names)
        cmd.set_input_values(args.device, DeviceName)
        return cmd

    def __init__(self, nbapi):
        super().__init__(nbapi)
        self._role_slug = None
        self._role = None
        self._kept_fields = frozenset()
        self._kept_custom_fields = frozenset()
        self._required_custom_fields = frozenset()

    def set_role(self, slug):
        self._role_slug = slug

    def set_kept_fields(self, names):
        "Fields as parse_fields() takes them, custom ones prefixed"
        names = frozenset(names)
        self._kept_fields = frozenset(
            name for name in names
            if not name.startswith(CUSTOM_FIELD_PREFIX))
        self._kept_custom_fields = frozenset(
            name[len(CUSTOM_FIELD_PREFIX):] for name in names
            if name.startswith(CUSTOM_FIELD_PREFIX))

    def prepare(self):
        self._required_custom_fields = frozenset(
            field.name for field in self.nbapi.extras.custom_fields.filter(
                object_type=DEVICE, required=True)
            if field.required and DEVICE in field.object_types)

        if self._role_slug is None:
            return

        self._role = self.nbapi.dcim.device_roles.get(slug=self._role_slug)
        if not self._role:
            raise NotFound(f'device role {self._role_slug}')

    def plan(self):
        """
        The work for every device, each planned knowing the earlier ones

        Two machines in one run can plan the same delete: cabled to
        each other, each zaps the other's port as its switch port, and
        a /31 between them is deleted from both sides. Nothing runs
        until everything is planned, so a later device leaves out what
        an earlier one already deletes, and counts those deletes when
        it weighs a link prefix -- the same outcome as zapping them one
        run at a time.
        """
        self.prepare()
        work_to_do = []
        for name in self._input:
            work_to_do.extend(self._plan_device(name, work_to_do))

        return work_to_do

    def plan_one(self, name: DeviceName):
        return self._plan_device(name, [])

    def _plan_device(self, name, earlier):
        "The work for this device that the earlier work does not do"
        device = self._get_device(name)
        nd_dev = named_id(device.name, device.id, parent=None)

        # A device id filter also takes in the interfaces of the
        # other members of a virtual chassis, which are not this
        # machine's; so the device is asked again here.
        ifaces = sorted(
            (iface for iface in self.nbapi.dcim.interfaces.filter(
                device_id=device.id) if iface.device.id == device.id),
            key=(lambda iface: natsort_key(iface.name)))
        by_id = {iface.id: iface for iface in ifaces}
        ips = self._by_interface(
            self.nbapi.ipam.ip_addresses.filter(device_id=device.id), by_id)
        macs = self._by_interface(
            self.nbapi.dcim.mac_addresses.filter(device_id=device.id), by_id)

        bmc_ids = self._bmc_ids(device, ifaces, ips)
        doomed = [
            iface for iface in ifaces
            if iface.type.value in VIRTUAL_TYPES
            and iface.id not in bmc_ids]
        kept = [
            iface for iface in ifaces
            if iface not in doomed and iface.id not in bmc_ids]

        # The far ends are checked before any work exists, so that a
        # refusal costs nothing.
        peers = self._switch_ports(kept)

        work_to_do = self._delete_services(device, nd_dev, ips, bmc_ids)
        for iface in kept:
            nd_iface = named_id(iface.name, iface.id, parent=nd_dev)
            self._delete_ips(work_to_do, ips, iface, nd_iface)
            port_values = {
                key: value for key, value in ZAPPED_PORT_VALUES.items()
                if current_value(iface, key) != value}
            if port_values:
                work_to_do.append(ModifyInterface(nd_iface, port_values))

        # Deepest first: NetBox refuses to delete a parent interface
        # that still has children.
        for iface in sorted(doomed, key=(
                lambda iface: -depth(iface, by_id))):
            nd_iface = named_id(iface.name, iface.id, parent=nd_dev)
            self._delete_ips(work_to_do, ips, iface, nd_iface)
            for mac in macs.get(iface.id, []):
                work_to_do.append(DeleteMacAddress(named_id(
                    str(mac.mac_address).lower(), mac.id, parent=nd_iface)))
            work_to_do.append(DeleteInterface(nd_iface))

        for tree in peers:
            work_to_do.extend(plan_zap(self.nbapi, tree))

        own_ips = [
            ipaddr for iface in kept + doomed
            for ipaddr in ips.get(iface.id, [])]
        work_to_do.extend(self._delete_link_prefixes(
            own_ips, earlier + work_to_do))

        update_values = self._device_values(device)
        if update_values:
            work_to_do.append(ModifyDevice(nd_dev, update_values))

        # NetBox refuses to delete a record twice. Ids are per table,
        # so the kind of work is part of what a delete is.
        done = {
            (type(work), work.name_id.id) for work in earlier
            if isinstance(work, FutureDelete)}
        return [
            work for work in work_to_do
            if not isinstance(work, FutureDelete)
            or (type(work), work.name_id.id) not in done]

    def _get_device(self, name):
        try:
            return get_device(self.nbapi, name)
        except NotFound as e:
            if self.nbapi.virtualization.virtual_machines.get(name=name):
                raise UnrecognisedItem(
                    f'{name} is a virtual machine, not a device') from e
            raise UnrecognisedItem(name) from e

    @staticmethod
    def _by_interface(records, by_id):
        "IP or MAC records by the id of the interface of ours they are on"
        found = {}
        for record in records:
            if record.assigned_object_type != INTERFACE:
                continue
            iface = record.assigned_object
            if iface is None or iface.id not in by_id:
                continue
            found.setdefault(iface.id, []).append(record)

        return found

    @staticmethod
    def _bmc_ids(device, ifaces, ips):
        """
        The ids of the interfaces that are the BMC

        The three ways device-bmcs knows one: by name, by the
        mgmt_only flag, or by holding the device's oob_ip.
        """
        oob_id = (device.oob_ip.id if device.oob_ip is not None else None)
        bmc_name = BMC_NAME.lower()

        return {
            iface.id for iface in ifaces
            if iface.name.lower() == bmc_name
            or iface.mgmt_only
            or any(ipaddr.id == oob_id for ipaddr in ips.get(iface.id, []))}

    def _switch_ports(self, ifaces):
        """
        The interface tree of each port at the far end of these

        An interface without a cable has no far end. A cable that ends
        on anything but a port -- nothing, a patch panel with nothing
        behind it, a subinterface -- raises PeerIsNotAPort.
        """
        trees = []
        for iface in ifaces:
            if iface.cable is None:
                continue

            where = f'{iface.device.name}:{iface.name}'
            ends_on = getattr(iface, 'connected_endpoints_type', None)
            peers = getattr(iface, 'connected_endpoints', None) or []
            if ends_on != INTERFACE or not peers:
                raise PeerIsNotAPort(
                    f'{where}: the cable ends on {ends_on or "nothing"}')

            # The peer names its device, which saves a lookup per
            # port; a switch is the far end of many of them.
            for peer in peers:
                tree = get_interface_tree(
                    self.nbapi, DevIface(f'{peer.device.name}:{peer.name}'),
                    device=peer.device)
                port = tree.if_parent
                if '.' in port.name or port.parent is not None:
                    raise PeerIsNotAPort(
                        f'{where}: the cable ends on '
                        f'{peer.device.name}:{port.name}, a subinterface')
                trees.append(tree)

        return trees

    def _delete_services(self, device, nd_dev, ips, bmc_ids):
        """
        Delete the services on the device but those of the BMC

        A service of the BMC lists IPs, and those are all on the BMC,
        which stays. One that lists none is the machine's.
        """
        bmc_ip_ids = {
            ipaddr.id for iface_id in bmc_ids
            for ipaddr in ips.get(iface_id, [])}

        # Every NetBox takes device_id, but a filter it does not know
        # is silently dropped; so each answer is checked here too.
        services = sorted(
            (service for service in self.nbapi.ipam.services.filter(
                device_id=device.id)
             if service_device_id(service) == device.id),
            key=(lambda service: natsort_key(service.name)))

        return [
            DeleteService(
                named_id(service.name, service.id, parent=nd_dev),
                service_ports(service))
            for service in services
            if not service.ipaddresses or not all(
                ipaddr.id in bmc_ip_ids for ipaddr in service.ipaddresses)]

    @staticmethod
    def _delete_ips(work_to_do, ips, iface, nd_iface):
        for ipaddr in ips.get(iface.id, []):
            work_to_do.append(DeleteIPAddress(
                named_id(ipaddr.address, ipaddr.id, parent=nd_iface)))

    def _device_values(self, device):
        "The fields of the device that need changing, and their new value"
        values = {}
        name = free_name(device.name)
        if name != device.name:
            values['name'] = name

        values.update(
            (key, value) for key, value in ZAPPED_VALUES.items()
            if key not in self._kept_fields
            and current_value(device, key) != value)

        if self._role is not None and device.role.id != self._role.id:
            values['role'] = self._role.id

        # Every device has every custom field there is for devices, if
        # only as None, so a name missing here is a typo.
        unknown = self._kept_custom_fields - set(device.custom_fields or {})
        if unknown:
            raise NotFound('custom field ' + ', '.join(
                CUSTOM_FIELD_PREFIX + name for name in sorted(unknown)))

        # NetBox refuses to empty a field it requires, and says so only
        # when the device is updated: after all the other work is done.
        kept = self._kept_custom_fields | self._required_custom_fields
        custom_fields = {
            key: None
            for key, value in (device.custom_fields or {}).items()
            if value is not None and key not in kept}
        if custom_fields:
            values['custom_fields'] = custom_fields

        return values

    def _delete_link_prefixes(self, own_ips, work_to_do):
        """
        Delete the /31 or /127 around each of these, the machine's own

        Only when every address in it is being deleted too. The other
        end of the link is usually the switch port zapped along with
        the machine; one that is still in use keeps its prefix.
        """
        deleted = {
            work.name_id.id for work in work_to_do
            if isinstance(work, DeleteIPAddress)}

        links = {}
        for ipaddr in own_ips:
            addr = ip_interface(str(ipaddr.address))
            prefixlen = POINT_TO_POINT_PREFIXLEN[addr.version]
            net = ip_network(f'{addr.ip}/{prefixlen}', strict=False)
            links.setdefault((net, vrf_id(ipaddr)), ipaddr.vrf)

        prefix_work = []
        for (net, vrf), vrf_rec in links.items():
            # The filters narrow it down, the match is made here: a
            # prefix filter does not say which VRF it means.
            prefixes = [
                prefix for prefix in self.nbapi.ipam.prefixes.filter(
                    prefix=str(net))
                if network_of(prefix) == net and vrf_id(prefix) == vrf]
            if not prefixes:
                continue

            in_use = [
                ipaddr for ipaddr in self.nbapi.ipam.ip_addresses.filter(
                    parent=str(net))
                if vrf_id(ipaddr) == vrf and ipaddr.id not in deleted]
            if in_use:
                continue

            nd_vrf = (
                named_id(vrf_rec.name, vrf, parent=None) if vrf else None)
            for prefix in prefixes:
                prefix_work.append(DeletePrefix(
                    named_id(str(net), prefix.id, parent=nd_vrf)))

        return prefix_work
