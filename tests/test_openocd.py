import argparse
import pytest
from shutil import which
import socket
import subprocess

from labgrid.driver.exception import ExecutionError
from labgrid.resource.remote import NetworkUSBDebugger
from labgrid.resource.udev import USBDebugger
from labgrid.driver.openocddriver import OpenOCDDriver
from labgrid.remote.client import ClientSession, UserError
from labgrid.util.helper import get_free_port


pytestmark = pytest.mark.skipif(not which("openocd"), reason="openocd not available")


def test_openocd_resource(target):
    r = USBDebugger(target, name=None, match={"sys_name": "1-12"})


def test_openocd_driver_activate(target):
    r = USBDebugger(target, name=None, match={"sys_name": "1-12"})
    r.avail = True
    d = OpenOCDDriver(target, name=None)
    target.activate(d)


def test_openocd_driver(target, tmpdir):
    r = USBDebugger(target, name=None, match={"sys_name": "1-12"})
    r.avail = True
    d = OpenOCDDriver(target, name=None, load_commands=["shutdown"])
    target.activate(d)
    d.load(__file__)

    with pytest.raises(subprocess.CalledProcessError):
        d.execute(["invalid_command_labgrid"])

    d.execute(["shutdown"])


@pytest.fixture
def debug_driver(target, tmp_path):
    """An OpenOCDDriver for an adapter that needs no hardware."""
    config = tmp_path / "dummy.cfg"
    config.write_text("adapter driver dummy\n")
    r = USBDebugger(target, name=None, match={"sys_name": "1-12"})
    r.avail = True
    d = OpenOCDDriver(target, name=None, config=str(config))
    target.activate(d)
    yield d
    target.deactivate(d)


@pytest.fixture
def agent(mocker):
    """Stands in for the agent which runs OpenOCD."""
    wrapper = mocker.patch("labgrid.driver.openocddriver.AgentWrapper").return_value
    wrapper.agent.poll.return_value = None
    agent = wrapper.load.return_value
    agent.start.return_value = {"ports": {"gdb": [4000, 4001]}, "output": []}
    agent.stop.return_value = []
    agent.get_status.return_value = True
    return agent


def connect(port):
    socket.create_connection(("127.0.0.1", port), timeout=5).close()


def test_openocd_debug_server(debug_driver):
    port = get_free_port()
    ports = debug_driver.start({"telnet": port, "tcl": None})

    assert list(ports) == ["telnet", "tcl"]
    assert ports["telnet"] == [port]
    connect(port)
    connect(ports["tcl"][0])
    assert debug_driver.get_status()

    debug_driver.stop()

    assert not debug_driver.get_status()
    with pytest.raises(OSError):
        connect(ports["telnet"][0])


def test_openocd_debug_server_blocks_bootstrap(debug_driver):
    debug_driver.start({"telnet": None})

    with pytest.raises(ExecutionError):
        debug_driver.load(__file__)
    with pytest.raises(ExecutionError):
        debug_driver.execute(["shutdown"])
    with pytest.raises(ExecutionError):
        debug_driver.start({"telnet": None})

    debug_driver.stop()
    debug_driver.execute(["shutdown"])


def test_openocd_debug_server_stopped_on_deactivate(target, debug_driver):
    port = debug_driver.start({"telnet": None})["telnet"][0]

    target.deactivate(debug_driver)

    with pytest.raises(OSError):
        connect(port)
    target.activate(debug_driver)


def test_openocd_debug_server_fails(debug_driver):
    debug_driver.debug_commands = ["invalid_command_labgrid"]

    with pytest.raises(ExecutionError, match="invalid_command_labgrid"):
        debug_driver.start({"telnet": None})

    assert not debug_driver.get_status()


def test_openocd_debug_server_gdb_port_busy(debug_driver, tmp_path):
    config = tmp_path / "target.cfg"
    config.write_text(
        "adapter driver dummy\n"
        "transport select jtag\n"
        "adapter speed 1000\n"
        "jtag newtap chip cpu -irlen 4 -expected-id 0\n"
        "target create chip.cpu arm7tdmi -chain-position chip.cpu\n"
    )
    debug_driver.config = [str(config)]

    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        port = busy.getsockname()[1]
        with pytest.raises(ExecutionError, match=f"^Error: couldn't bind gdb to socket on port {port}"):
            debug_driver.start({"gdb": port})

    assert not debug_driver.get_status()


@pytest.mark.parametrize("proxy_required", [False, True])
def test_openocd_debug_server_remote(target, agent, mocker, proxy_required):
    r = NetworkUSBDebugger(target, name=None, host="exporter", busnum=1, devnum=2, path="1-2", vendor_id=1, model_id=2)
    mocker.patch.object(r.manager, "poll")
    r.avail = True
    if proxy_required:
        r.extra = {"proxy_required": True, "proxy": "proxy"}
    host = "proxy" if proxy_required else "exporter"
    wrapper = mocker.patch("labgrid.driver.openocddriver.AgentWrapper")
    wrapper.return_value.load.return_value = agent
    sshmanager_get = mocker.patch("labgrid.driver.openocddriver.sshmanager.get")
    ssh = sshmanager_get.return_value
    ssh.add_port_forward.side_effect = lambda host, port, local_port: local_port
    agent.start.return_value = {"ports": {"gdb": [4000]}, "output": []}
    d = OpenOCDDriver(target, name=None)
    target.activate(d)
    port = get_free_port()

    assert d.start({"gdb": port}) == {"gdb": [port]}

    wrapper.assert_called_once_with(host)
    sshmanager_get.assert_called_with(host)
    assert "gdb_port 0" in agent.start.call_args.args[0]
    ssh.add_port_forward.assert_called_once_with("localhost", 4000, port)

    d.stop()

    ssh.remove_port_forward.assert_called_once_with("localhost", 4000)
    wrapper.return_value.close.assert_called_once()


@pytest.fixture
def client_session(target, mocker):
    """A labgrid-client session for a place which provides the target."""
    session = object.__new__(ClientSession)
    session.args = argparse.Namespace(name=None, gdb=None, telnet=None, tcl=None)
    session.get_acquired_place = lambda: argparse.Namespace(name="test")
    session._get_target = lambda place: target
    mocker.patch("labgrid.remote.client.time", **{"sleep.side_effect": KeyboardInterrupt})
    return session


def test_openocd_client_debug(client_session, debug_driver, agent, capsys):
    client_session.debug()

    out = capsys.readouterr().out
    assert "gdb server listening on localhost:4000\ngdb server listening on localhost:4001\n" in out
    assert agent.start.call_args.args[1] == ["gdb"]
    agent.stop.assert_called_once()

    agent.start.return_value = {"ports": {"telnet": [4444], "tcl": [4003]}, "output": []}
    client_session.args.telnet = 4444
    client_session.args.tcl = 0

    client_session.debug()

    out = capsys.readouterr().out
    assert out.startswith("telnet server listening on localhost:4444\ntcl server listening on localhost:4003\n")
    command, services = agent.start.call_args.args
    assert {"gdb_port disabled", "telnet_port 4444", "tcl_port 0"} <= set(command)
    assert services == ["telnet", "tcl"]


def test_openocd_client_debug_server_exits(client_session, debug_driver, agent):
    agent.get_status.return_value = False

    with pytest.raises(UserError, match="debug server exited"):
        client_session.debug()

    agent.stop.assert_called_once()
