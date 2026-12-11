import io
import sys
from argparse import ArgumentTypeError
from types import SimpleNamespace as NS

import pytest

from nbtools.command import ProcessMode, STDIN_ARG
from nbtools.exceptions import NotFound, PeerIsNotAPort, UnrecognisedItem
from nbtools.synccmd.zap_dev import (
    ZapDeviceCommand, free_name, parse_fields, service_device_id)
from nbtools.types import DeviceName

from ..nbstub import FakeNetbox, Named


def a_netbox():
    """
    node1 in use as a k8s worker, cabled to leaf1 and to mgmt1

    Its BMC holds the oob_ip and is cabled to mgmt1:swp9. eno1 holds
    one end of a /31 in vrf-red and of a /127, whose other ends are on
    leaf1:swp3, which has a subinterface of its own. bond0 and bond0.100 are
    software, and so are lo and cilium_host. The /31 on bond0.100 has
    its other end on leaf9, which is not zapped.

    Its services: k8s-api on bond0's IP, k8s-mgmt on none, and
    ipmi on the BMC's IP. leaf1 has a service of its own.
    """
    nb = FakeNetbox()
    red = nb.add_vrf('vrf-red')
    nb.node = nb.add_device(
        'node1', role='k8s', description='k8s worker', tags=['k8s'],
        platform=nb.add_platform('ubuntu'),
        tenant=Named(id=1201, name='acme'),
        local_context_data={'ntp': '10.0.0.1'},
        custom_fields={'owner': 'alice', 'rack_u': None},
        comments='Bought in 2020')
    leaf1 = nb.add_device('leaf1', role='switch')
    leaf9 = nb.add_device('leaf9', role='switch')
    mgmt1 = nb.add_device('mgmt1', role='switch')

    nb.bmc = nb.add_interface(nb.node, 'BMC', mgmt_only=True)
    nb.bmc_ip = nb.add_ip('10.9.0.5/24', iface=nb.bmc)
    nb.set_oob_ip(nb.node, nb.bmc_ip)
    nb.bmc_mac = nb.add_mac('AA:BB:CC:00:00:01', iface=nb.bmc)
    nb.mgmt_port = nb.add_interface(mgmt1, 'swp9', tags=['bmc'])
    nb.add_cable(nb.bmc, nb.mgmt_port)

    lo = nb.add_interface(nb.node, 'lo', type_='virtual')
    nb.add_ip('192.0.2.10/32', iface=lo)

    nb.eno1 = nb.add_interface(
        nb.node, 'eno1', vrf=red, mode='tagged',
        tagged_vlans=[nb.add_vlan(20)])
    nb.eno1.description = 'to leaf1'
    nb.eno1_mac = nb.add_mac('AA:BB:CC:00:00:02', iface=nb.eno1)
    nb.add_ip('10.1.0.1/31', iface=nb.eno1, vrf=red)
    nb.add_ip('2001:db8::1/127', iface=nb.eno1)
    nb.add_prefix('10.1.0.0/31', vrf=red)
    nb.add_prefix('10.1.0.0/31')
    nb.add_prefix('2001:db8::/127')
    nb.swp3 = nb.add_interface(
        leaf1, 'swp3', tags=['k8s'], mode='access',
        untagged_vlan=nb.add_vlan(10))
    nb.swp3.description = 'node1 eno1'
    nb.add_ip('10.1.0.0/31', iface=nb.swp3, vrf=red)
    nb.add_ip('2001:db8::/127', iface=nb.swp3)
    swp3_10 = nb.add_interface(leaf1, 'swp3.10', parent=nb.swp3)
    nb.add_ip('10.4.0.0/31', iface=swp3_10)
    nb.add_cable(nb.eno1, nb.swp3)

    nb.add_interface(nb.node, 'eno2')

    bond0 = nb.add_interface(nb.node, 'bond0', type_='lag')
    nb.add_ip('10.2.0.1/24', iface=bond0)
    vlan100 = nb.add_interface(nb.node, 'bond0.100', parent=bond0)
    nb.add_ip('10.3.0.1/31', iface=vlan100)
    nb.add_prefix('10.3.0.0/31')
    nb.add_ip('10.3.0.0/31', iface=nb.add_interface(leaf9, 'swp1.100'))

    cilium = nb.add_interface(nb.node, 'cilium_host', type_='virtual')
    nb.add_mac('AA:BB:CC:00:00:03', iface=cilium)

    nb.add_service(nb.node, 'k8s-mgmt', [443])
    nb.add_service(
        nb.node, 'k8s-api', [6443, 10250],
        ipaddrs=nb.ipam.ip_addresses.filter(address='10.2.0.1/24'))
    nb.ipmi = nb.add_service(nb.node, 'ipmi', [623], 'udp', [nb.bmc_ip])
    nb.leaf_ssh = nb.add_service(leaf1, 'ssh', [22])

    return nb


def a_command(nb, *names, role=None, keep=()):
    cmd = ZapDeviceCommand(nb)
    cmd.set_role(role)
    cmd.set_kept_fields(keep)
    cmd.set_input_values([
        (name if name == STDIN_ARG else DeviceName(name))
        for name in names], DeviceName)
    return cmd


def listing(cmd):
    return [str(work) for work in cmd.plan()]


def test_the_plan_frees_the_machine_then_zaps_its_switch_port():
    cmd = a_command(a_netbox(), 'node1')

    assert listing(cmd) == [
        'node1 del service k8s-api tcp/6443,10250',
        'node1 del service k8s-mgmt tcp/443',
        'node1:eno1 del ip 10.1.0.1/31',
        'node1:eno1 del ip 2001:db8::1/127',
        'node1 set int eno1 mode=None tagged_vlans=[] vrf=None',
        'node1:bond0.100 del ip 10.3.0.1/31',
        'node1 del int bond0.100',
        'node1:bond0 del ip 10.2.0.1/24',
        'node1 del int bond0',
        'node1:cilium_host del mac aa:bb:cc:00:00:03',
        'node1 del int cilium_host',
        'node1:lo del ip 192.0.2.10/32',
        'node1 del int lo',
        'leaf1:swp3.10 del ip 10.4.0.0/31',
        'leaf1 del int swp3.10',
        'leaf1:swp3 del ip 10.1.0.0/31',
        'leaf1:swp3 del ip 2001:db8::/127',
        'leaf1 set int swp3 description= mode=None untagged_vlan=None '
        'tags=[]',
        'del prefix 10.1.0.0/31 vrf vrf-red',
        'del prefix 2001:db8::/127',
        'set dev node1 name=FREE: node1 description= tags=[] '
        'platform=None status=offline tenant=None local_context_data=None '
        "custom_fields={'owner': None}",
    ]


def test_after_the_zap_the_machine_has_its_ports_and_its_bmc():
    nb = a_netbox()
    assert a_command(nb, 'node1').run(ProcessMode.YES) == 0

    assert sorted(
        iface.name for iface in nb.dcim.interfaces.filter(
            device_id=nb.node.id)) == ['BMC', 'eno1', 'eno2']
    assert nb.ipam.ip_addresses.filter(device_id=nb.node.id) == [nb.bmc_ip]
    assert nb.dcim.mac_addresses.filter(device_id=nb.node.id) == [
        nb.bmc_mac, nb.eno1_mac]

    eno1 = nb.dcim.interfaces.get(nb.eno1.id)
    assert (eno1.description, eno1.vrf, eno1.mode, eno1.tagged_vlans) == (
        'to leaf1', None, None, [])

    node = nb.dcim.devices.get(nb.node.id)
    assert (node.name, node.description) == ('FREE: node1', '')
    assert node.comments == 'Bought in 2020'
    assert node.status.value == 'offline'
    assert node.role.name == 'k8s'
    assert (node.tags, node.platform, node.tenant) == ([], None, None)
    assert node.local_context_data is None
    assert node.custom_fields == {'owner': None, 'rack_u': None}
    assert node.oob_ip is nb.bmc_ip


def test_the_switch_ports_lose_their_config_but_the_bmc_one():
    nb = a_netbox()
    a_command(nb, 'node1').run(ProcessMode.YES)

    swp3 = nb.dcim.interfaces.get(nb.swp3.id)
    assert (swp3.description, swp3.mode, swp3.untagged_vlan, swp3.tags) == (
        '', None, None, [])
    assert swp3.cable is not None
    assert nb.dcim.interfaces.get(name='swp3.10') is None

    assert [tag.slug for tag in nb.mgmt_port.tags] == ['bmc']


def test_the_services_go_but_those_of_the_bmc():
    "ipmi listens on the BMC's IP only; the BMC stays, and so does it"
    nb = a_netbox()
    a_command(nb, 'node1').run(ProcessMode.YES)

    assert nb.ipam.services.all() == [nb.ipmi, nb.leaf_ssh]


def test_a_service_on_the_bmc_and_another_ip_goes():
    nb = a_netbox()
    nb.ipmi.ipaddresses.append(
        nb.ipam.ip_addresses.get(address='192.0.2.10/32'))

    assert 'node1 del service ipmi udp/623' in listing(
        a_command(nb, 'node1'))


def test_a_service_is_only_taken_from_its_own_device():
    "A NetBox that ignores device_id answers with every service"
    nb = a_netbox()
    services = nb.ipam.services
    nb.ipam.services = NS(filter=(lambda **kwargs: services.all()))

    assert [
        work for work in listing(a_command(nb, 'node1'))
        if ' service ' in work] == [
        'node1 del service k8s-api tcp/6443,10250',
        'node1 del service k8s-mgmt tcp/443',
    ]


@pytest.mark.parametrize('service, device_id', [
    (NS(parent_object_type='dcim.device', parent_object_id=5), 5),
    (NS(parent_object_type='virtualization.virtualmachine',
        parent_object_id=5), None),
    (NS(device=NS(id=5), virtual_machine=None), 5),
    (NS(device=None, virtual_machine=NS(id=5)), None),
])
def test_a_service_names_its_device_both_before_and_after_4_3(
        service, device_id):
    assert service_device_id(service) == device_id


def test_a_link_prefix_goes_only_when_its_addresses_all_go():
    """
    10.1.0.0/31 in vrf-red and 2001:db8::/127 go; the global
    10.1.0.0/31 stays, and so does 10.3.0.0/31, whose other end is on
    leaf9
    """
    nb = a_netbox()
    a_command(nb, 'node1').run(ProcessMode.YES)

    assert sorted(
        (str(prefix.prefix), str(prefix.vrf))
        for prefix in nb.ipam.prefixes.all()) == [
        ('10.1.0.0/31', 'None'), ('10.3.0.0/31', 'None')]


def test_a_switch_is_not_looked_up_by_name():
    nb = a_netbox()
    asked = []
    get = nb.dcim.devices.get
    nb.dcim.devices.get = (
        lambda *args, **kwargs: asked.append(kwargs) or get(*args, **kwargs))
    listing(a_command(nb, 'node1'))

    assert asked == [{'name': 'node1'}]


def test_a_zapped_device_is_no_work():
    nb = a_netbox()
    a_command(nb, 'node1').run(ProcessMode.YES)

    assert a_command(nb, 'FREE: node1').plan() == []


@pytest.mark.parametrize('before, after', [
    ('node1', 'FREE: node1'),
    ('FREE: node1', 'FREE: node1'),
    ('FREE (was-planned: node3)', 'FREE (was-planned: node3)'),
    ('FREEBSD1', 'FREE: FREEBSD1'),
])
def test_the_name_is_freed_once(before, after):
    assert free_name(before) == after


def test_the_rename_comes_last_so_a_failed_run_is_redone_by_name():
    nb = a_netbox()

    assert str(a_command(nb, 'node1').plan()[-1]).startswith(
        'set dev node1 name=FREE: node1 ')


def test_role_replaces_the_role():
    nb = a_netbox()
    free = nb.add_role('free')
    a_command(nb, 'node1', role='free').run(ProcessMode.YES)

    assert nb.dcim.devices.get(nb.node.id).role is free


def test_a_kept_custom_field_is_left_as_it_is():
    "NetBox refuses to empty one it requires"
    nb = a_netbox()
    a_command(nb, 'node1', keep=['cf_owner']).run(ProcessMode.YES)

    node = nb.dcim.devices.get(nb.node.id)
    assert node.custom_fields == {'owner': 'alice', 'rack_u': None}
    assert node.name == 'FREE: node1'


def test_a_custom_field_netbox_requires_is_left_as_it_is():
    "NetBox would refuse the rename for it, at the very end of the run"
    nb = a_netbox()
    nb.add_custom_field('owner', required=True)
    nb.add_custom_field('rack_u')
    a_command(nb, 'node1').run(ProcessMode.YES)

    node = nb.dcim.devices.get(nb.node.id)
    assert node.custom_fields == {'owner': 'alice', 'rack_u': None}
    assert node.name == 'FREE: node1'


def test_a_custom_field_required_elsewhere_is_emptied():
    nb = a_netbox()
    nb.add_custom_field('owner', object_types=['dcim.interface'],
                        required=True)

    assert listing(a_command(nb, 'node1'))[-1].endswith(
        "custom_fields={'owner': None}")


def test_an_unknown_custom_field_to_keep_is_refused():
    "A typo would otherwise empty the field it meant to keep"
    with pytest.raises(NotFound, match='custom field cf_ownr'):
        a_command(
            a_netbox(), 'node1', keep=['cf_owner', 'cf_ownr']).plan()


def test_a_kept_field_is_left_as_it_is():
    nb = a_netbox()
    a_command(nb, 'node1', keep=['tenant', 'status']).run(ProcessMode.YES)

    node = nb.dcim.devices.get(nb.node.id)
    assert (node.tenant.name, node.status.value) == ('acme', 'active')
    assert (node.name, node.platform) == ('FREE: node1', None)


def test_the_fields_to_keep_are_a_comma_list():
    assert parse_fields('tenant, cf_owner') == ['tenant', 'cf_owner']


@pytest.mark.parametrize('value, error', [
    ('tenant,', 'an empty name'),
    ('comments', 'comments: not a field zap-device changes'),
    ('owner', 'owner: not a field'),
    ('cf_', 'cf_: a custom field needs a name'),
    ('name', 'the name always says the machine is free'),
    ('role', 'only with --role'),
])
def test_a_field_zap_device_does_not_change_is_refused(value, error):
    with pytest.raises(ArgumentTypeError, match=error):
        parse_fields(value)


def test_an_unknown_role_is_refused():
    with pytest.raises(NotFound):
        a_command(a_netbox(), 'node1', role='nope').plan()


def test_the_interface_holding_the_oob_ip_is_the_bmc_whatever_its_name():
    nb = FakeNetbox()
    node = nb.add_device('node2')
    ipmi = nb.add_interface(node, 'ipmi')
    nb.set_oob_ip(node, nb.add_ip('10.9.0.6/24', iface=ipmi))
    nb.add_ip('10.2.0.6/24', iface=nb.add_interface(node, 'eno1'))

    assert listing(a_command(nb, 'node2')) == [
        'node2:eno1 del ip 10.2.0.6/24',
        'set dev node2 name=FREE: node2 status=offline',
    ]


def test_an_interface_goes_by_its_type_not_its_name():
    "lo goes for being virtual; typed as a port, it would be one"
    nb = FakeNetbox()
    node = nb.add_device('FREE: node2', status='offline')
    nb.add_interface(node, 'lo', type_='1000base-t')

    assert listing(a_command(nb, 'FREE: node2')) == []


def test_a_virtual_machine_is_refused():
    nb = a_netbox()
    nb.add_vm('vm1')

    with pytest.raises(UnrecognisedItem, match='vm1 is a virtual machine'):
        a_command(nb, 'vm1').plan()


def test_an_unknown_device_is_refused():
    with pytest.raises(UnrecognisedItem):
        a_command(a_netbox(), 'node9').plan()


def test_a_cable_to_a_subinterface_refuses_the_device():
    nb = a_netbox()
    nb.swp3.parent = nb.add_interface(nb.swp3.device, 'swp30')

    with pytest.raises(PeerIsNotAPort, match='node1:eno1'):
        a_command(nb, 'node1').plan()


def test_a_cable_to_a_dotted_name_refuses_the_device():
    nb = a_netbox()
    nb.add_cable(nb.eno1, nb.add_interface(
        nb.swp3.device, 'swp4.1', type_='1000base-t'))

    with pytest.raises(PeerIsNotAPort, match='leaf1:swp4.1'):
        a_command(nb, 'node1').plan()


def test_a_cable_into_a_patch_panel_refuses_the_device():
    nb = a_netbox()
    nb.eno1.connected_endpoints = None
    nb.eno1.connected_endpoints_type = None

    with pytest.raises(PeerIsNotAPort, match='ends on nothing'):
        a_command(nb, 'node1').plan()


def test_a_refused_device_is_left_as_it_was():
    nb = a_netbox()
    nb.add_cable(nb.eno1, nb.add_interface(
        nb.swp3.device, 'swp4.1', type_='1000base-t'))

    with pytest.raises(PeerIsNotAPort):
        a_command(nb, 'node1').run(ProcessMode.YES)

    node = nb.dcim.devices.get(nb.node.id)
    assert (node.name, node.description) == ('node1', 'k8s worker')
    assert len(nb.ipam.ip_addresses.filter(device_id=nb.node.id)) == 6


def test_the_devices_can_come_off_stdin(monkeypatch, capsys):
    monkeypatch.setattr(sys, 'stdin', io.StringIO('node1\n'))
    nb = a_netbox()

    assert a_command(nb, STDIN_ARG).run(ProcessMode.YES) == 0
    assert 'node1 del int bond0' in capsys.readouterr().out


def a_second_node(nb, cabled):
    """
    node2, whose eno1 holds 10.7.0.1/31 opposite node1:eno2

    Cabled, each machine's plan zaps the other's port as its switch
    port. Not cabled, only the /31 joins them.
    """
    node2 = nb.add_device('node2', role='k8s')
    nb.node2_eno1 = nb.add_interface(node2, 'eno1')
    nb.add_ip('10.7.0.1/31', iface=nb.node2_eno1)
    eno2 = nb.dcim.interfaces.get(name='eno2', device_id=nb.node.id)
    nb.add_ip('10.7.0.0/31', iface=eno2)
    nb.add_prefix('10.7.0.0/31')
    if cabled:
        nb.add_cable(eno2, nb.node2_eno1)
    return nb


def test_two_machines_cabled_together_are_zapped_in_one_run():
    nb = a_second_node(a_netbox(), cabled=True)
    work = listing(a_command(nb, 'node1', 'node2'))

    assert len(work) == len(set(work))
    assert work.count('node2:eno1 del ip 10.7.0.1/31') == 1
    assert work.count('node1:eno2 del ip 10.7.0.0/31') == 1
    assert work.count('del prefix 10.7.0.0/31') == 1

    assert a_command(nb, 'node1', 'node2').run(ProcessMode.YES) == 0
    assert nb.ipam.ip_addresses.filter(
        device_id=nb.node2_eno1.device.id) == []
    assert '10.7.0.0/31' not in [
        str(prefix.prefix) for prefix in nb.ipam.prefixes.all()]


@pytest.mark.parametrize('names', [
    ('node1', 'node2'), ('node2', 'node1')])
def test_a_link_prefix_between_two_zapped_machines_goes(names):
    nb = a_second_node(a_netbox(), cabled=False)
    a_command(nb, *names).run(ProcessMode.YES)

    assert '10.7.0.0/31' not in [
        str(prefix.prefix) for prefix in nb.ipam.prefixes.all()]
