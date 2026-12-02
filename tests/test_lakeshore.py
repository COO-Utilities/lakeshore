"""Unit tests for the LakeshoreController class.

These tests do not require hardware: a fake socket is injected into the
controller so that sent commands can be inspected and replies scripted.
"""
# pylint: disable=protected-access, redefined-outer-name, missing-function-docstring
import logging
import socket
from errno import EISCONN, ECONNREFUSED

import pytest

import lakeshore as lakeshore_module
from lakeshore import LakeshoreController


# --------------------------------------------------------------------------
# Test helpers
# --------------------------------------------------------------------------
class FakeSocket:
    """Minimal stand-in for socket.socket.

    * ``send`` records every payload in ``sent`` (optionally raising first).
    * ``recv`` pops scripted replies from ``replies``; when the socket is in
      non-blocking mode (as used by ``_clear_socket``) it raises
      ``BlockingIOError`` once the buffered ``pending`` data is exhausted.
    """

    def __init__(self, replies=None, pending=None, connect_error=None,
                 send_failures=0):
        self.replies = list(replies or [])
        self.pending = list(pending or [])
        self.connect_error = connect_error
        self.send_failures = send_failures
        self.sent = []
        self.blocking = True
        self.connected_to = None
        self.closed = False
        self.shutdown_called = False

    def connect(self, address):
        if self.connect_error is not None:
            raise self.connect_error
        self.connected_to = address

    def send(self, data):
        if self.send_failures > 0:
            self.send_failures -= 1
            raise socket.error("send failed")
        self.sent.append(data)
        return len(data)

    def recv(self, _size):
        if not self.blocking:
            if self.pending:
                return self.pending.pop(0)
            raise BlockingIOError
        if self.replies:
            return self.replies.pop(0)
        return b''

    def setblocking(self, flag):
        self.blocking = flag

    def shutdown(self, _how):
        self.shutdown_called = True

    def close(self):
        self.closed = True


def make_controller(replies=None, **kwargs):
    """Return a controller 'connected' to a FakeSocket with scripted replies."""
    kwargs.setdefault('log', False)
    ctrl = LakeshoreController(**kwargs)
    ctrl.socket = FakeSocket(replies=replies)
    ctrl.host = '127.0.0.1'
    ctrl.port = 7777
    ctrl._set_connected(True)
    return ctrl


def reply(text):
    """Encode a controller reply with the Lakeshore line terminator."""
    return f"{text}\r\n".encode('utf-8')


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    """Make _read_reply's polling loop instantaneous."""
    monkeypatch.setattr(lakeshore_module.time, 'sleep', lambda _s: None)


@pytest.fixture
def ctrl():
    return make_controller()


# --------------------------------------------------------------------------
# Construction
# --------------------------------------------------------------------------
def test_not_connected():
    controller = LakeshoreController(log=False)
    assert not controller.connected
    assert not controller.is_connected()


def test_not_initialized():
    controller = LakeshoreController(log=False)
    assert not controller.initialized
    assert not controller.is_initialized()


def test_default_is_model336_celsius():
    controller = LakeshoreController(log=False)
    assert controller.model336
    assert controller.celsius
    assert controller.sensors == {'A': 1, 'B': 2, 'C': 3, 'D': 4}
    assert set(controller.outputs) == {'1', '2'}


def test_kelvin_option():
    controller = LakeshoreController(log=False, celsius=False)
    assert not controller.celsius


def test_model336_with_opt3062_sensors():
    controller = LakeshoreController(log=False, opt3062=True)
    assert controller.sensors == {'A': 1, 'B': 2, 'C': 3,
                                  'D1': 4, 'D2': 5, 'D3': 6, 'D4': 7, 'D5': 8}
    assert 'D' not in controller.sensors


def test_model224_sensors_and_no_outputs():
    controller = LakeshoreController(log=False, model336=False)
    assert not controller.model336
    assert controller.outputs is None
    assert len(controller.sensors) == 12
    assert controller.sensors['A'] == 1
    assert controller.sensors['D5'] == 12


def test_outputs_are_independent_dicts():
    controller = LakeshoreController(log=False)
    controller.outputs['1']['setpoint'] = 42.0
    assert controller.outputs['2']['setpoint'] == 0.0


def test_set_celsius_and_kelvin():
    controller = LakeshoreController(log=False)
    controller.set_kelvin()
    assert not controller.celsius
    controller.set_celsius()
    assert controller.celsius


# --------------------------------------------------------------------------
# Connection handling
# --------------------------------------------------------------------------
def test_connection_refused():
    """Connecting to a closed local port must fail cleanly."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    controller = LakeshoreController(log=False)
    controller.connect('127.0.0.1', port)
    assert not controller.connected


@pytest.mark.parametrize('host, port', [
    (12345, 50000),         # host must be a string
    ('127.0.0.1', '50000'),  # port must be an int
])
def test_connect_invalid_params(host, port):
    controller = LakeshoreController(log=False)
    # hardware_device_base.validate_connection_params() calls self.logger
    # unconditionally, so it crashes when log=False; give it a plain logger.
    controller.logger = logging.getLogger('test_lakeshore')
    controller.connect(host, port)
    assert not controller.connected
    assert controller.socket is None


@pytest.mark.parametrize('con_type', ['serial', 'bogus'])
def test_connect_unsupported_type(con_type):
    controller = LakeshoreController(log=False)
    controller.connect('127.0.0.1', 50000, con_type=con_type)
    assert not controller.connected


def test_connect_success_clears_socket(monkeypatch):
    fake = FakeSocket(pending=[b'stale data'])
    monkeypatch.setattr(lakeshore_module.socket, 'socket', lambda *a, **k: fake)
    controller = LakeshoreController(log=False)
    controller.connect('10.0.0.5', 7777)
    assert controller.connected
    assert controller.host == '10.0.0.5'
    assert controller.port == 7777
    assert fake.connected_to == ('10.0.0.5', 7777)
    assert fake.pending == []   # stale data drained
    assert fake.blocking        # blocking mode restored


def test_connect_already_connected(monkeypatch):
    err = OSError(EISCONN, 'already connected')
    fake = FakeSocket(connect_error=err)
    monkeypatch.setattr(lakeshore_module.socket, 'socket', lambda *a, **k: fake)
    controller = LakeshoreController(log=False)
    controller.connect('10.0.0.5', 7777)
    assert controller.connected


def test_connect_error(monkeypatch):
    err = OSError(ECONNREFUSED, 'refused')
    fake = FakeSocket(connect_error=err)
    monkeypatch.setattr(lakeshore_module.socket, 'socket', lambda *a, **k: fake)
    controller = LakeshoreController(log=False)
    controller.connect('10.0.0.5', 7777)
    assert not controller.connected
    assert controller.status == -1
    assert 'Connection error' in controller.status_string


def test_disconnect(ctrl):
    fake = ctrl.socket
    ctrl.disconnect()
    assert not ctrl.connected
    assert ctrl.socket is None
    assert fake.shutdown_called
    assert fake.closed


def test_disconnect_when_not_connected():
    controller = LakeshoreController(log=False)
    controller.disconnect()     # must not raise
    assert not controller.connected


def test_disconnect_oserror(ctrl):
    def boom(_how):
        raise OSError(1, 'boom')
    ctrl.socket.shutdown = boom
    ctrl.disconnect()
    assert not ctrl.connected
    assert ctrl.socket is None


# --------------------------------------------------------------------------
# Low-level command / reply handling
# --------------------------------------------------------------------------
def test_command_no_args(ctrl):
    assert ctrl.command('*rst') == 'OK'
    assert ctrl.socket.sent == [b'*rst\r\n']


def test_command_string_arg(ctrl):
    ctrl.command('setp', '1')
    assert ctrl.socket.sent == [b'setp 1\r\n']


def test_command_list_args(ctrl):
    ctrl.command('pid', ['1', '50.0', '20.0', '0.0'])
    assert ctrl.socket.sent == [b'pid 1,50.0,20.0,0.0\r\n']


def test_command_list_with_non_string_rejected(ctrl):
    assert ctrl.command('pid', ['1', 50.0]) == 'ERROR'
    assert ctrl.socket.sent == []


def test_command_invalid_arg_type_rejected(ctrl):
    assert ctrl.command('setp', 1) == 'ERROR'
    assert ctrl.socket.sent == []


def test_query_reads_reply(ctrl):
    ctrl.socket.replies = [reply('LSCI,MODEL336,12345,2.9')]
    assert ctrl.command('*idn?') == 'LSCI,MODEL336,12345,2.9'


def test_query_reply_in_chunks(ctrl):
    ctrl.socket.replies = [b'+12.', b'345', b'\r\n']
    assert ctrl.command('crdg?', 'A') == '+12.345'


def test_command_sets_status(ctrl):
    ctrl.command('*rst')
    assert ctrl.status == 0
    assert ctrl.status_string == 'Command sent to lakeshore: *rst'


def test_send_retries_then_succeeds(monkeypatch, ctrl):
    """A failed send triggers a disconnect/reconnect and a retry."""
    fake = ctrl.socket
    fake.send_failures = 1
    monkeypatch.setattr(lakeshore_module.socket, 'socket', lambda *a, **k: fake)
    assert ctrl.command('*rst') == 'OK'
    assert fake.sent == [b'*rst\r\n']
    assert ctrl.connected


def test_send_gives_up_after_retries(monkeypatch, ctrl):
    fake = ctrl.socket
    fake.send_failures = 10
    monkeypatch.setattr(lakeshore_module.socket, 'socket', lambda *a, **k: fake)
    with pytest.raises(IOError):
        ctrl.command('*rst')
    # The command lock must be released even after a failure.
    assert not ctrl.lock.locked()


def test_send_reconnects_when_disconnected(monkeypatch):
    fake = FakeSocket()
    monkeypatch.setattr(lakeshore_module.socket, 'socket', lambda *a, **k: fake)
    controller = LakeshoreController(log=False)
    controller.host = '10.0.0.5'
    controller.port = 7777
    assert controller.command('*rst') == 'OK'
    assert controller.connected
    assert fake.sent == [b'*rst\r\n']


def test_read_reply_retries_after_timeout(ctrl):
    """A timed-out recv keeps the partial reply and tries again."""
    chunks = [b'+1.0', OSError(lakeshore_module.ETIMEDOUT, 'timed out'), b'\r\n']

    def recv(_size):
        item = chunks.pop(0)
        if isinstance(item, Exception):
            raise item
        return item
    ctrl.socket.recv = recv
    assert ctrl._read_reply() == '+1.0'


def test_read_reply_gives_up_after_timeout(monkeypatch, ctrl):
    """With no terminator, return whatever arrived once 1 s has elapsed."""
    clock = iter([0.0, 0.5, 2.0])
    monkeypatch.setattr(lakeshore_module.time, 'time', lambda: next(clock))
    chunks = [b'+1.0']

    def recv(_size):
        if chunks:
            return chunks.pop(0)
        raise OSError(lakeshore_module.ETIMEDOUT, 'timed out')
    ctrl.socket.recv = recv
    assert ctrl._read_reply() == '+1.0'


# --------------------------------------------------------------------------
# Temperatures
# --------------------------------------------------------------------------
def test_get_temperature_celsius(ctrl):
    ctrl.socket.replies = [reply('+23.456')]
    assert ctrl.get_temperature('A') == pytest.approx(23.456)
    assert ctrl.socket.sent == [b'crdg? A\r\n']


def test_get_temperature_kelvin():
    controller = make_controller(replies=[reply('+77.350')], celsius=False)
    assert controller.get_temperature('B') == pytest.approx(77.35)
    assert controller.socket.sent == [b'krdg? B\r\n']


def test_get_temperature_lowercase_sensor(ctrl):
    ctrl.socket.replies = [reply('-10.0')]
    assert ctrl.get_temperature('c') == pytest.approx(-10.0)


def test_get_temperature_unknown_sensor(ctrl):
    assert ctrl.get_temperature('Z') is None
    assert ctrl.socket.sent == []


def test_get_temperature_opt3062_sensor():
    controller = make_controller(replies=[reply('+5.0')], opt3062=True)
    assert controller.get_temperature('D3') == pytest.approx(5.0)
    assert controller.get_temperature('D') is None


def test_get_temperature_model224_sensor():
    controller = make_controller(replies=[reply('+4.2')], model336=False)
    assert controller.get_temperature('C4') == pytest.approx(4.2)


# --------------------------------------------------------------------------
# Heater availability checks
# --------------------------------------------------------------------------
@pytest.mark.parametrize('htr', ['1', '2', 1, 2])
def test_check_heater_valid(ctrl, htr):
    assert ctrl._check_heater(htr) == str(htr)


@pytest.mark.parametrize('htr', ['0', '3', 'A', None])
def test_check_heater_invalid(ctrl, htr):
    assert ctrl._check_heater(htr) is None


def test_check_heater_model224():
    controller = make_controller(model336=False)
    assert controller._check_heater('1') is None


@pytest.mark.parametrize('method, expected', [
    ('get_heater_settings', None),
    ('get_heater_mode', None),
    ('get_heater_setpoint', None),
    ('get_heater_pid', None),
    ('get_heater_output', None),
    ('get_heater_status', 'unknown'),
    ('set_heater_mode', False),
    ('set_heater_setpoint', False),
    ('set_heater_pid', False),
])
def test_heater_methods_reject_bad_output(ctrl, method, expected):
    assert getattr(ctrl, method)('3') == expected
    assert ctrl.socket.sent == []


@pytest.mark.parametrize('method', [
    'get_heater_settings', 'get_heater_mode', 'get_heater_setpoint',
    'get_heater_pid', 'get_heater_output',
])
def test_heater_methods_unavailable_on_model224(method):
    controller = make_controller(model336=False)
    assert getattr(controller, method)('1') is None
    assert controller.socket.sent == []


# --------------------------------------------------------------------------
# Heater getters
# --------------------------------------------------------------------------
def test_get_heater_settings(ctrl):
    ctrl.socket.replies = [reply('2,3,0.5,1')]
    assert ctrl.get_heater_settings('1') == (50, 1.141, 0.5, 'current')
    assert ctrl.socket.sent == [b'htrset? 1\r\n']


def test_get_heater_settings_power_display(ctrl):
    ctrl.socket.replies = [reply('1,4,0.0,2')]
    assert ctrl.get_heater_settings('2') == (25, 2.0, 0.0, 'power')


def test_get_heater_mode(ctrl):
    ctrl.socket.replies = [reply('1,2,0')]
    assert ctrl.get_heater_mode('1') == (1, 2, 0)
    assert ctrl.socket.sent == [b'outmode? 1\r\n']


def test_get_heater_setpoint(ctrl):
    ctrl.socket.replies = [reply('+25.000')]
    assert ctrl.get_heater_setpoint('2') == pytest.approx(25.0)
    assert ctrl.socket.sent == [b'setp? 2\r\n']


def test_get_heater_pid(ctrl):
    ctrl.socket.replies = [reply('+50.0,+20.0,+0.0')]
    assert ctrl.get_heater_pid('1') == (50.0, 20.0, 0.0)
    assert ctrl.socket.sent == [b'pid? 1\r\n']


@pytest.mark.parametrize('code, expected', [
    ('0', 'no error'),
    ('1', 'heater open load'),
    ('2', 'heater short'),
    ('9', 'unknown'),
])
def test_get_heater_status(ctrl, code, expected):
    ctrl.socket.replies = [reply(code)]
    assert ctrl.get_heater_status('1') == expected
    assert ctrl.socket.sent == [b'htrst? 1\r\n']


def test_get_heater_output(ctrl):
    ctrl.socket.replies = [reply('+42.5')]
    assert ctrl.get_heater_output('1') == pytest.approx(42.5)
    assert ctrl.socket.sent == [b'htr? 1\r\n']


def test_get_heater_output_garbage(ctrl):
    ctrl.socket.replies = [reply('garbage')]
    assert ctrl.get_heater_output('1') is None


def test_get_heater_accepts_int_output(ctrl):
    ctrl.socket.replies = [reply('+10.0')]
    assert ctrl.get_heater_setpoint(1) == pytest.approx(10.0)


# --------------------------------------------------------------------------
# Heater setters
# --------------------------------------------------------------------------
def test_set_heater_mode(ctrl):
    assert ctrl.set_heater_mode('1', mode=1, sinput=2, powerup=1)
    assert ctrl.socket.sent == [b'outmode 1,1,2,1\r\n']
    assert ctrl.outputs['1']['mode'] == 1
    assert ctrl.outputs['1']['input'] == 2
    assert ctrl.outputs['1']['powerup'] == 1


def test_set_heater_setpoint(ctrl):
    assert ctrl.set_heater_setpoint('2', 25.5)
    assert ctrl.socket.sent == [b'setp 2,25.5\r\n']
    assert ctrl.outputs['2']['setpoint'] == 25.5


def test_set_heater_setpoint_int_output(ctrl):
    assert ctrl.set_heater_setpoint(1, 10.0)
    assert ctrl.outputs['1']['setpoint'] == 10.0


def test_set_heater_pid(ctrl):
    assert ctrl.set_heater_pid('1', 50.0, 20.0, 0.0)
    assert ctrl.socket.sent == [b'pid 1,50.0,20.0,0.0\r\n']
    assert (ctrl.outputs['1']['p'], ctrl.outputs['1']['i'],
            ctrl.outputs['1']['d']) == (50.0, 20.0, 0.0)


@pytest.mark.parametrize('pval, ival, dval', [
    (0.0, 20.0, 0.0),       # p below range
    (1000.1, 20.0, 0.0),    # p above range
    (50.0, 0.05, 0.0),      # i below range
    (50.0, 1001.0, 0.0),    # i above range
    (50.0, 20.0, -0.1),     # d below range
    (50.0, 20.0, 200.1),    # d above range
    (-1.0, -1.0, -1.0),     # defaults
])
def test_set_heater_pid_out_of_range(ctrl, pval, ival, dval):
    assert not ctrl.set_heater_pid('1', pval, ival, dval)
    assert ctrl.socket.sent == []
    assert 'out of range' in ctrl.status_string


# --------------------------------------------------------------------------
# initialize()
# --------------------------------------------------------------------------
def test_initialize_not_connected():
    controller = LakeshoreController(log=False)
    controller.initialize()
    assert not controller.initialized


def test_initialize_model336(ctrl):
    per_heater = [
        reply('1,2,0.0,2'),     # htrset?
        reply('0'),             # htrst?
        reply('+20.0'),         # setp?
        reply('1,1,0'),         # outmode?
        reply('50.0,20.0,1.0'),  # pid?
    ]
    ctrl.socket.replies = [reply('LSCI,MODEL336,X,1.0')] + per_heater * 2
    ctrl.initialize()
    assert ctrl.initialized
    assert ctrl.revision == 'LSCI,MODEL336,X,1.0'
    for htr in ('1', '2'):
        out = ctrl.outputs[htr]
        assert out['resistance'] == 25
        assert out['max_current'] == 1.0
        assert out['user_max_current'] == 0.0
        assert out['htr_display'] == 'power'
        assert out['status'] == 'no error'
        assert out['setpoint'] == 20.0
        assert (out['mode'], out['input'], out['powerup']) == (1, 1, 0)
        assert (out['p'], out['i'], out['d']) == (50.0, 20.0, 1.0)
    assert ctrl.socket.sent[0] == b'*idn?\r\n'


def test_initialize_model224():
    controller = make_controller(replies=[reply('LSCI,MODEL224,X,1.0')],
                                 model336=False)
    controller.initialize()
    assert controller.initialized
    assert controller.revision == 'LSCI,MODEL224,X,1.0'
    assert controller.socket.sent == [b'*idn?\r\n']


# --------------------------------------------------------------------------
# get_atomic_value()
# --------------------------------------------------------------------------
def test_atomic_value_sensor(ctrl):
    ctrl.socket.replies = [reply('+1.5')]
    assert ctrl.get_atomic_value('a') == pytest.approx(1.5)
    assert ctrl.socket.sent == [b'crdg? a\r\n']


def test_atomic_value_heater_output(ctrl):
    ctrl.socket.replies = [reply('+30.0')]
    assert ctrl.get_atomic_value('2') == pytest.approx(30.0)
    assert ctrl.socket.sent == [b'htr? 2\r\n']


def test_atomic_value_setpoint(ctrl):
    ctrl.socket.replies = [reply('+12.0')]
    assert ctrl.get_atomic_value('setpoint1') == pytest.approx(12.0)
    assert ctrl.socket.sent == [b'setp? 1\r\n']


def test_atomic_value_unknown(ctrl):
    assert ctrl.get_atomic_value('bogus') is None
    assert ctrl.socket.sent == []


def test_atomic_value_help(ctrl, capsys):
    assert ctrl.get_atomic_value('help') is None
    out = capsys.readouterr().out
    for name in ('A', 'B', 'C', 'D', '1', '2', 'setpoint1', 'setpoint2'):
        assert name in out
    assert ctrl.socket.sent == []


def test_atomic_value_help_model224(capsys):
    controller = make_controller(model336=False)
    assert controller.get_atomic_value('help') is None
    out = capsys.readouterr().out
    assert 'D5' in out
    assert 'setpoint' not in out


def test_atomic_value_model224_sensor():
    controller = make_controller(replies=[reply('+3.0')], model336=False)
    assert controller.get_atomic_value('D1') == pytest.approx(3.0)


@pytest.mark.parametrize('item', ['bogus', '1', 'setpoint1'])
def test_atomic_value_model224_unknown(item):
    controller = make_controller(model336=False)
    assert controller.get_atomic_value(item) is None
    assert controller.socket.sent == []
