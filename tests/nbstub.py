"""
Hand-rolled stand-ins for the pynetbox objects.

The recorded fixtures next to the tests in synccmd/ suit the commands
that talk to a lot of NetBox at once: they pin the request bodies, and
they were cheap to make because a real run produced them. These stubs
suit the other kind, where the logic is small and a recording would
bury it.
"""
from ipaddress import ip_interface, ip_network
from types import SimpleNamespace as NS

import pynetbox
import requests


def an_iface(name, devname, id_=5319, devid=538):
    return NS(id=id_, name=name, device=NS(id=devid, name=devname))


def a_vm_iface(name, vmname, id_=100, vmid=7):
    """
    Stand in for a virtualization.vminterface

    It has .virtual_machine and no .device at all, and its id comes
    from a different table than a dcim.interface id.
    """
    return NS(id=id_, name=name, virtual_machine=NS(id=vmid, name=vmname))


def a_mac(id_, value, iface=None):
    "Stand in for a pynetbox dcim.mac_addresses record"
    if iface is None:
        kind = None
    elif getattr(iface, 'virtual_machine', None) is not None:
        kind = 'virtualization.vminterface'
    else:
        kind = 'dcim.interface'

    return NS(
        id=id_, mac_address=value, assigned_object=iface,
        assigned_object_type=kind)


def an_nbapi(*macs, iface=None):
    """
    An nbapi holding these MAC records.

    Pass iface to make the device and interface lookups resolve to it,
    for the commands that take a DEV:IFACE target.
    """
    def filter_macs(q=None, **kwargs):
        # Stand in for the freeform q= search, substring matches and all.
        return [
            mac for mac in macs
            if q is None or q.lower() in str(mac.mac_address).lower()]

    nbapi = NS(dcim=NS(
        mac_addresses=NS(all=(lambda: list(macs)), filter=filter_macs),
        devices=NS(get=(lambda **kwargs: iface and iface.device)),
        interfaces=NS(
            get=(lambda **kwargs: iface),
            filter=(lambda **kwargs: []))))

    # What was deleted, for the tests that execute a plan.
    nbapi.deleted = []
    nbapi.dcim.mac_addresses.delete = nbapi.deleted.append

    return nbapi


# Where each kind of record starts counting. Deliberately far apart:
# device #5 and virtual machine #5 are not the same machine, and a test
# that mixes the two up should say so rather than pass.
FIRST_ID = {
    'cables': 100,
    'prefixes': 200,
    'vrfs': 300,
    'devices': 400,
    'interfaces': 500,
    'virtual_machines': 700,
    'vminterfaces': 800,
    'ip_addresses': 900,
    'mac_addresses': 1000,
    'clusters': 1100,
    'tenants': 1200,
    'tenant_groups': 1300,
    'object_types': 1400,
    'sites': 1500,
    'manufacturers': 1600,
    'device_roles': 1700,
    'platforms': 1800,
    'services': 1900,
    'custom_fields': 2000,
}

# The object types a FakeNetbox knows about: one per kind of record it
# can hold, as (app_label, model).
OBJECT_TYPES = (
    ('dcim', 'cable'),
    ('dcim', 'device'),
    ('dcim', 'interface'),
    ('dcim', 'macaddress'),
    ('ipam', 'ipaddress'),
    ('ipam', 'prefix'),
    ('ipam', 'vrf'),
    ('tenancy', 'tenant'),
    ('tenancy', 'tenantgroup'),
    ('virtualization', 'cluster'),
    ('virtualization', 'virtualmachine'),
    ('virtualization', 'vminterface'),
)


class Named(NS):
    """
    A record that renders as its name, the way a pynetbox one does

    It hashes by id too, because get_interfaces_by_name() puts
    interfaces in a set and a plain SimpleNamespace is unhashable.
    """
    def __str__(self):
        return self.name

    def __hash__(self):
        return hash(self.id)


def a_tag(tag):
    "Turn 'corelink' into the tag object NetBox nests in a record"
    if isinstance(tag, str):
        return Named(id=None, name=tag, slug=tag)

    return tag


def a_termination(iface):
    "One end of a cable, shaped the way the cable serializer nests it"
    return NS(
        object_type='dcim.interface', object_id=iface.id, object=iface)


def _rel_id(record, name):
    "The id of a related record, or None when it has none"
    related = getattr(record, name, None)
    return (related.id if related is not None else None)


def _assigned_id(record, kind):
    "The id of the assigned object, but only if it is of this kind"
    if record.assigned_object_type != kind:
        return None
    return record.assigned_object.id


# How a filter keyword picks its records. NetBox has one of these per
# relation; only the ones the commands actually pass are listed, so an
# unknown keyword raises instead of quietly matching everything.
def _family(record):
    "The address family of a prefix or an address record"
    if hasattr(record, 'prefix'):
        return ip_network(str(record.prefix), strict=False).version

    return ip_interface(str(record.address)).version


def _slugs(record):
    return [tag.slug for tag in getattr(record, 'tags', [])]


def _kind(iface):
    """
    'physical', 'virtual' or 'wireless', the way NetBox's kind= says

    NetBox refuses a cable on the latter two; together they are its
    NONCONNECTABLE_IFACE_TYPES.
    """
    type_ = iface.type.value
    if type_ in ('virtual', 'bridge', 'lag'):
        return 'virtual'
    if type_.startswith(('ieee802.11', 'ieee802.15', 'other-wireless')):
        return 'wireless'
    return 'physical'


def _manufacturer_id(record):
    "The id of the maker of a device's type, or None"
    device_type = getattr(record, 'device_type', None)
    return (_rel_id(device_type, 'manufacturer') if device_type else None)


def _device_id(record):
    """
    The id of the device a record is on, or None

    An interface names its device. An IP or a MAC address is on one
    through its interface, which is how NetBox's device_id filter
    reads it for those. A service, from NetBox 4.3 on, has a parent
    object, which may be a device.
    """
    if hasattr(record, 'device'):
        return _rel_id(record, 'device')
    if hasattr(record, 'parent_object_type'):
        return (
            record.parent_object_id
            if record.parent_object_type == 'dcim.device' else None)
    if getattr(record, 'assigned_object_type', None) != 'dcim.interface':
        return None
    return _rel_id(record.assigned_object, 'device')


def _object_type_name(value):
    """
    'dcim.interface' for an object type id, or for that name itself

    The ids are the ones FakeNetbox hands out to OBJECT_TYPES, in
    order, which every instance does the same way. NetBox 4.4 and up
    take the name as well.
    """
    if isinstance(value, str) and not value.isdigit():
        assert tuple(value.split('.')) in OBJECT_TYPES, (
            f'no object type {value}')
        return value
    index = int(value) - FIRST_ID['object_types']
    assert 0 <= index < len(OBJECT_TYPES), f'no object type #{value}'
    return '.'.join(OBJECT_TYPES[index])


FILTERS = {
    'id': (lambda rec, val: rec.id == val),
    'tag': (lambda rec, val: val in _slugs(rec)),
    'cluster_id': (lambda rec, val: _rel_id(rec, 'cluster') == val),
    'site_id': (lambda rec, val: _rel_id(rec, 'site') == val),
    'manufacturer_id': (lambda rec, val: _manufacturer_id(rec) == val),
    'q': (lambda rec, val: val.lower() in str(rec.name).lower()),
    'family': (lambda rec, val: _family(rec) == int(val)),
    'assigned_object_id__empty': (
        lambda rec, val: (rec.assigned_object is None) == bool(val)),
    'assigned_object_type': (
        lambda rec, val: rec.assigned_object_type == _object_type_name(val)),
    'mgmt_only': (lambda rec, val: bool(rec.mgmt_only) == bool(val)),
    'object_type': (
        lambda rec, val: _object_type_name(val) in rec.object_types),
    'required': (lambda rec, val: bool(rec.required) == bool(val)),
    'name': (lambda rec, val: rec.name == val),
    'app_label': (lambda rec, val: rec.app_label == val),
    'model': (lambda rec, val: rec.model == val),
    'name__ie': (lambda rec, val: rec.name.lower() == val.lower()),
    'name__isw': (lambda rec, val: rec.name.lower().startswith(val.lower())),
    'address': (lambda rec, val: str(rec.address) == str(val)),
    'prefix': (
        lambda rec, val: (
            ip_network(str(rec.prefix), strict=False)
            == ip_network(val, strict=False))),
    'parent': (
        lambda rec, val: (
            ip_interface(str(rec.address)).ip
            in ip_network(val, strict=False))),
    'slug': (lambda rec, val: rec.slug == val),
    'device_id': (lambda rec, val: _device_id(rec) == val),
    'unterminated': (
        lambda rec, val: (
            not rec.a_terminations or not rec.b_terminations)
        == bool(val)),
    'cabled': (lambda rec, val: (rec.cable is not None) == bool(val)),
    'enabled': (lambda rec, val: bool(rec.enabled) == bool(val)),
    'mark_connected': (
        lambda rec, val: bool(rec.mark_connected) == bool(val)),
    'kind': (lambda rec, val: _kind(rec) == val),
    'type': (lambda rec, val: rec.type.value == val),
    'type__n': (lambda rec, val: rec.type.value != val),
    'lag_id': (lambda rec, val: _rel_id(rec, 'lag') == val),
    'parent_id': (lambda rec, val: _rel_id(rec, 'parent') == val),
    'virtual_machine_id': (
        lambda rec, val: _rel_id(rec, 'virtual_machine') == val),
    'interface_id': (
        lambda rec, val: _assigned_id(rec, 'dcim.interface') == val),
    'vminterface_id': (
        lambda rec, val: _assigned_id(
            rec, 'virtualization.vminterface') == val),
}


def matches(record, key, value):
    """
    Whether one filter keyword matches, a list meaning "any of these"

    NetBox reads a repeated query parameter as an OR -- ?id=1&id=2 --
    and pynetbox spells that as a list. An *empty* list is the trap
    worth failing on rather than modelling: it sends no parameter at
    all, so NetBox answers with the whole table, while matching
    nothing here would quietly look like a filter that worked.
    """
    if isinstance(value, (list, tuple, set)):
        assert value, f'{key}=[] would read the whole table'
        return any(FILTERS[key](record, one) for one in value)

    return FILTERS[key](record, value)


class FakeEndpoint:
    """
    The calls a command makes on one NetBox endpoint, over a list

    The writes land in the same list the reads come from, which is the
    point of it: a CreateInterface, and then the named_lambda that
    looks the new interface up by name, have to agree.
    """
    def __init__(self, records=(), on_create=None, on_update=None):
        self.records = list(records)
        self.created = []
        self.updated = []
        self.deleted = []
        self._on_create = on_create
        self._on_update = on_update

    def all(self):
        return list(self.records)

    def filter(self, *args, **kwargs):
        assert not args, f'freeform search not stubbed here: {args}'
        return [
            record for record in self.records
            if all(matches(record, key, value)
                   for key, value in kwargs.items())]

    def get(self, *args, **kwargs):
        if args:
            # nbapi.dcim.interfaces.get(5319), the by-id form.
            assert len(args) == 1 and not kwargs, (args, kwargs)
            kwargs = {'id': args[0]}

        found = self.filter(**kwargs)
        assert len(found) <= 1, found
        return (found[0] if found else None)

    def create(self, values):
        assert self._on_create, 'this endpoint does not create'
        record = self._on_create(values)
        self.records.append(record)
        self.created.append(values)
        return record

    def update(self, updates):
        assert self._on_update, 'this endpoint does not update'
        for update in updates:
            values = dict(update)
            record = self.get(values.pop('id'))
            assert record is not None, update
            self._on_update(record, values)
            self.updated.append(update)

    def delete(self, ids):
        for id_ in ids:
            record = self.get(id_)
            assert record is not None, id_
            self.records.remove(record)
            self.deleted.append(id_)


def a_404(path):
    "The response NetBox gives for an API path it has no route for"
    response = requests.Response()
    response.status_code = 404
    response.reason = 'Not Found'
    response.url = f'https://netbox.invalid/api/{path}/'
    response.request = requests.Request('GET', response.url).prepare()
    response._content = b'{"detail": "Not found."}'
    return response


class GoneEndpoint:
    """
    An endpoint this NetBox version does not have

    Every call on it raises the pynetbox RequestError a 404 gets, so
    a command falling back to the older endpoint can be tested.
    """
    def __init__(self, path):
        self.path = path

    def __getattr__(self, name):
        def not_found(*args, **kwargs):
            raise pynetbox.RequestError(a_404(self.path))
        return not_found


class FakeNetbox:
    """
    A small NetBox held in memory: VRFs, devices, interfaces, VMs, IPs

    Enough for migrate-gateway, which reads five endpoints and writes to
    two. A recording would show the same calls, but it takes a real
    NetBox to make one and forty entries of JSON to read it; what the
    tests are about here is which subinterface an IP ends up on, and
    that is one assert against this.

    Build it by adding records, then hand the instance to the command:

        nb = FakeNetbox()
        red = nb.add_vrf('vrf-red')
        leaf1 = nb.add_device('leaf1')
        swp34 = nb.add_interface(leaf1, 'swp34')
        sub = nb.add_interface(leaf1, 'swp34.1234', parent=swp34, vrf=red)

    The object types live at core.object_types from NetBox 4.6 on,
    and at extras.object_types before that. Pass version=(4, 6) for
    the newer one; the endpoint the version lacks answers with a 404.
    """
    def __init__(self, version=(4, 5)):
        self._next_id = dict(FIRST_ID)

        object_types = FakeEndpoint(
            NS(id=self._take_id('object_types'), app_label=app_label,
               model=model)
            for app_label, model in OBJECT_TYPES)
        custom_fields = FakeEndpoint()
        if version >= (4, 6):
            self.core = NS(object_types=object_types)
            self.extras = NS(
                object_types=GoneEndpoint('extras/object-types'),
                custom_fields=custom_fields)
        else:
            self.core = NS(object_types=GoneEndpoint('core/object-types'))
            self.extras = NS(
                object_types=object_types, custom_fields=custom_fields)

        self.ipam = NS(
            prefixes=FakeEndpoint(),
            services=FakeEndpoint(),
            vrfs=FakeEndpoint(),
            ip_addresses=FakeEndpoint(on_update=self._update_ip))
        self.dcim = NS(
            cables=FakeEndpoint(),
            devices=FakeEndpoint(on_update=self._update_device),
            device_roles=FakeEndpoint(),
            interfaces=FakeEndpoint(
                on_create=self._create_interface,
                on_update=self._update_interface),
            mac_addresses=FakeEndpoint(),
            manufacturers=FakeEndpoint(),
            sites=FakeEndpoint())
        self.virtualization = NS(
            clusters=FakeEndpoint(),
            virtual_machines=FakeEndpoint(),
            interfaces=FakeEndpoint())
        self.tenancy = NS(
            tenants=FakeEndpoint(),
            tenant_groups=FakeEndpoint())

    def _take_id(self, kind):
        id_ = self._next_id[kind]
        self._next_id[kind] = id_ + 1
        return id_

    # -- reading side: build the world --

    def add_prefix(self, prefix, vrf=None, status='active', role=None):
        "An ipam.prefix, in a VRF or in the global table"
        if isinstance(role, str):
            role = Named(id=None, name=role, slug=role)

        record = Named(
            id=self._take_id('prefixes'), prefix=prefix, vrf=vrf, role=role,
            name=prefix, description='', tags=[], tenant=None,
            status=NS(value=status, label=status.title()))
        self.ipam.prefixes.records.append(record)
        return record

    def add_vrf(self, name):
        vrf = Named(id=self._take_id('vrfs'), name=name)
        self.ipam.vrfs.records.append(vrf)
        return vrf

    def add_device(
            self, name, cluster=None, oob_ip=None, device_bays=0,
            site=None, manufacturer=None, role=None, **fields):
        """
        A dcim.device, with the two counts its serializer carries

        manufacturer is the maker of the device's type, which is the
        only place a device has one; the type itself is not modelled.

        interface_count keeps itself up to date as interfaces are
        added. device_bays is the count only -- a chassis is a
        chassis here whether or not the bays themselves exist,
        because nothing in the tree reads dcim.device_bays.

        The role is the one by that name, filed on first use; NetBox
        requires a device to have one. The other fields a device has
        and zap-device empties come in through fields: tags as names,
        status as its value, the rest as is.
        """
        values = dict(
            description='', comments='', platform=None, tenant=None,
            local_context_data=None, custom_fields={}, tags=(),
            status='active')
        values.update(fields)
        values['tags'] = [a_tag(tag) for tag in values['tags']]
        values['status'] = NS(
            value=values['status'], label=values['status'].title())

        device = Named(
            id=self._take_id('devices'), name=name, cluster=cluster,
            site=site, device_type=NS(manufacturer=manufacturer),
            role=self.add_role(role or 'server'),
            oob_ip=oob_ip, interface_count=0, device_bay_count=device_bays,
            **values)
        self.dcim.devices.records.append(device)
        return device

    @staticmethod
    def set_oob_ip(device, ipaddr):
        """
        Point a device at its out-of-band address, after the fact

        Which is the order it happens in: the address needs the
        interface, and the interface needs the device. NetBox nests
        the brief serializer here -- no assigned_object -- but this
        hands over the whole record, so a command that reaches for
        more than id and address passes against the stub and fails
        against NetBox. Only id and address are safe to use.
        """
        device.oob_ip = ipaddr
        return ipaddr

    def add_role(self, name):
        "The dcim.device_role of that name, filed if it is new"
        role = self.dcim.device_roles.get(slug=name)
        if role is None:
            role = Named(
                id=self._take_id('device_roles'), name=name, slug=name)
            self.dcim.device_roles.records.append(role)
        return role

    def add_platform(self, name):
        "A dcim.platform; only ever nested in a device here"
        return Named(id=self._take_id('platforms'), name=name, slug=name)

    def add_cluster(self, name):
        cluster = Named(id=self._take_id('clusters'), name=name)
        self.virtualization.clusters.records.append(cluster)
        return cluster

    def add_site(self, name):
        site = Named(id=self._take_id('sites'), name=name, slug=name)
        self.dcim.sites.records.append(site)
        return site

    def add_manufacturer(self, name):
        maker = Named(id=self._take_id('manufacturers'), name=name, slug=name)
        self.dcim.manufacturers.records.append(maker)
        return maker

    def add_tenant(self, name, description='', group=False):
        "A tenancy.tenant, or a tenancy.tenant_group when group is set"
        kind = ('tenant_groups' if group else 'tenants')
        record = Named(
            id=self._take_id(kind), name=name, slug=name,
            description=description)
        getattr(self.tenancy, kind).records.append(record)
        return record

    def add_interface(
            self, device, name, parent=None, vrf=None, type_=None,
            label='', tags=(), mode=None, tagged_vlans=(),
            untagged_vlan=None, mgmt_only=False, enabled=True,
            mark_connected=False, lag=None):
        "A dcim.interface, with the fields the interface commands copy"
        iface = self.make_interface(
            device, name, parent=parent, vrf=vrf, type_=type_, label=label,
            tags=tags, mode=mode, tagged_vlans=tagged_vlans,
            untagged_vlan=untagged_vlan, mgmt_only=mgmt_only,
            enabled=enabled, mark_connected=mark_connected, lag=lag)
        self.dcim.interfaces.records.append(iface)
        return iface

    def make_interface(
            self, device, name, parent=None, vrf=None, type_=None,
            label='', tags=(), mode=None, tagged_vlans=(),
            untagged_vlan=None, mgmt_only=False, enabled=True,
            mark_connected=False, lag=None):
        "Build the record without filing it; create() does the filing"
        if type_ is None:
            type_ = ('virtual' if parent else '1000base-t')

        # NetBox counts these on the device. Every caller of this
        # files what it builds -- add_interface() straight away, and
        # _create_interface() through create() -- so the count is
        # kept here rather than in each of them.
        if device is not None:
            device.interface_count += 1

        iface = Named(
            id=self._take_id('interfaces'), name=name, device=device,
            parent=parent, vrf=vrf, description='', enabled=enabled,
            mark_connected=mark_connected, lag=lag, label=label,
            mode=(NS(value=mode, label=mode.title()) if mode else None),
            tags=[a_tag(tag) for tag in tags],
            tagged_vlans=list(tagged_vlans), untagged_vlan=untagged_vlan,
            type=NS(value=type_, label=type_), cable=None,
            link_peers=[], link_peers_type=None,
            connected_endpoints=None, connected_endpoints_type=None,
            mgmt_only=mgmt_only)
        return iface

    def add_cable(self, a_end=None, b_end=None, status='connected'):
        """
        A dcim.cable, and the link_peers it puts on each end.

        Either end may be left out, which is what an unattached cable
        looks like. NetBox keeps the far end of a cable on the
        interface as link_peers, so this sets both sides of that too:
        the tag check reads them rather than walking back through the
        cable. With no patch panels here, the far end is the connected
        endpoint as well.
        """
        cable = Named(
            id=self._take_id('cables'), name='', label='',
            status=NS(value=status, label=status.title()),
            a_terminations=[a_termination(a_end)] if a_end else [],
            b_terminations=[a_termination(b_end)] if b_end else [])
        self.dcim.cables.records.append(cable)

        for near, far in ((a_end, b_end), (b_end, a_end)):
            if near is None:
                continue
            near.cable = cable
            if far is not None:
                near.link_peers = [far]
                near.link_peers_type = self._object_type(far)
                near.connected_endpoints = [far]
                near.connected_endpoints_type = self._object_type(far)

        return cable

    def add_vlan(self, vid, name=None):
        return Named(id=vid, vid=vid, name=(name or f'vlan{vid}'))

    def add_mac(self, value, iface=None):
        "A dcim.mac_address, on an interface or on nothing"
        record = Named(
            id=self._take_id('mac_addresses'), mac_address=value,
            name=value, description='', tags=[],
            assigned_object=iface,
            assigned_object_type=self._object_type(iface))
        self.dcim.mac_addresses.records.append(record)
        return record

    def add_vm(self, name, cluster=None):
        vm = Named(
            id=self._take_id('virtual_machines'), name=name, cluster=cluster)
        self.virtualization.virtual_machines.records.append(vm)
        return vm

    def add_vm_interface(self, vm, name):
        iface = Named(
            id=self._take_id('vminterfaces'), name=name, virtual_machine=vm,
            enabled=True, mode=None)
        self.virtualization.interfaces.records.append(iface)
        return iface

    def add_ip(self, address, iface=None, vrf=None, status='active'):
        "An ipam.ip_address, on a device interface, a VM interface or neither"
        ipaddr = Named(
            id=self._take_id('ip_addresses'), address=address, vrf=vrf,
            name=address,
            description='', dns_name='', role=None, tags=[], tenant=None,
            status=NS(value=status, label=status.title()),
            assigned_object=iface,
            assigned_object_type=self._object_type(iface))
        self.ipam.ip_addresses.records.append(ipaddr)
        return ipaddr

    def add_custom_field(
            self, name, object_types=('dcim.device',), required=False):
        "The definition of a custom field; the records hold the values"
        field = Named(
            id=self._take_id('custom_fields'), name=name,
            object_types=list(object_types), required=required)
        self.extras.custom_fields.records.append(field)
        return field

    def add_service(self, device, name, ports, protocol='tcp', ipaddrs=()):
        "An ipam.service on a device, shaped the way NetBox 4.3+ has it"
        service = Named(
            id=self._take_id('services'), name=name,
            parent_object_type='dcim.device', parent_object_id=device.id,
            parent=device, protocol=NS(value=protocol, label=protocol.upper()),
            ports=list(ports), ipaddresses=list(ipaddrs),
            description='', tags=[])
        self.ipam.services.records.append(service)
        return service

    @staticmethod
    def _object_type(iface):
        if iface is None:
            return None
        if getattr(iface, 'virtual_machine', None) is not None:
            return 'virtualization.vminterface'
        return 'dcim.interface'

    # -- writing side: what the work items do --

    def _create_interface(self, values):
        "Turn the POST body back into a record, ids resolved to objects"
        return self.make_interface(
            self.dcim.devices.get(values['device']),
            values['name'],
            parent=(
                self.dcim.interfaces.get(values['parent'])
                if values.get('parent') else None),
            vrf=(
                self.ipam.vrfs.get(values['vrf'])
                if values.get('vrf') else None),
            type_=values.get('type'))

    def _update_interface(self, record, values):
        "The PATCH body back onto the record, choices and ids resolved"
        for key, value in values.items():
            if key in ('type', 'mode'):
                value = (NS(value=value, label=value) if value else None)
            elif key == 'vrf':
                value = (self.ipam.vrfs.get(value) if value else None)
            elif key == 'untagged_vlan':
                assert value is None, 'vlans are not filed; clear only'
            elif key in ('tags', 'tagged_vlans'):
                assert value == [], 'tags/vlans by id: clear only'
            else:
                assert key in ('description', 'label'), key
            setattr(record, key, value)

    def _update_device(self, record, values):
        "The PATCH body back onto the record, the custom fields merged"
        for key, value in values.items():
            if key == 'status':
                value = NS(value=value, label=value.title())
            elif key == 'role':
                value = self.dcim.device_roles.get(value)
            elif key == 'custom_fields':
                value = {**record.custom_fields, **value}
            elif key == 'tags':
                assert value == [], 'tags by id: clear only'
            elif key in ('platform', 'tenant'):
                assert value is None, f'{key} is not filed; clear only'
            else:
                assert key in (
                    'name', 'description', 'local_context_data'), key
            setattr(record, key, value)

    def _update_ip(self, record, values):
        for key, value in values.items():
            setattr(record, key, value)

        if 'assigned_object_id' in values:
            assert record.assigned_object_type == 'dcim.interface', record
            record.assigned_object = self.dcim.interfaces.get(
                values['assigned_object_id'])

    # -- what the tests ask about afterwards --

    def where_is(self, ipaddr):
        "'leaf1:swp34.1234' for an assigned IP, or None"
        iface = self.ipam.ip_addresses.get(ipaddr.id).assigned_object
        if iface is None:
            return None

        holder = getattr(iface, 'device', None) or iface.virtual_machine
        return f'{holder.name}:{iface.name}'
