"""
Standalone diagnostic comparing Module 1 (192.168.1.201) against Module 2
(192.168.1.202), since observed command lag only shows up on Module 1.

Checks two things:
  1. Raw network reachability/latency via the system ping utility (packet
     loss or jitter specific to one module's IP would point to a network/
     cable/switch-port issue, or a duplicate IP on that address).
  2. Actual relay command round-trip time (connect -> send -> recv -> close),
     sent strictly one at a time - same as Modbus/modbus.py's serial
     behavior, so this isolates connect/ack latency from anything
     GUI-related.

Only ever sends OFF (a no-op per the relay's own firmware if it's already
off) - never ON - to avoid actuating real hardware (valves, etc.) during
testing. Double-check the two test relays below are actually off before
running.

Note: this measures how fast each module ACKs a command over TCP, not how
fast it physically actuates the relay. If Module 1's ack latency looks the
same as Module 2's but users still see delayed physical actuation, that
points to a queue *after* the ack, inside the module's own firmware -
network-level tests can't see that; the module's own diagnostics/reset would
be the next step.
"""
import socket
import statistics
import subprocess
import time

MOD_1_IP = "192.168.1.201"
MOD_2_IP = "192.168.1.202"
MODBUS_PORT = 502
MOD_ID = 1

# Relay (1-32) to use for the timing test on each module. Only OFF is ever
# sent, so pick relays you're confident are already off.
MOD_1_TEST_RELAY = 1
MOD_2_TEST_RELAY = 17

NUM_PING_PACKETS = 20
NUM_RELAY_COMMANDS = 20


def _fc05(unit_id, coil_addr, val_h, val_l):
    header = bytes([0x00, 0x00, 0x00, 0x00, 0x00, 0x06, unit_id])
    addr_h = (coil_addr >> 8) & 0xFF
    addr_l = coil_addr & 0xFF
    payload = bytes([0x05, addr_h, addr_l, val_h, val_l])
    return header + payload


def _relay_channel(relay_num):
    """Returns (target_ip, modbus_addr) for a 1-based relay number."""
    idx = relay_num - 1
    if idx < 16:
        return MOD_1_IP, idx
    return MOD_2_IP, idx - 16


def send_off(relay_num):
    """Sends OFF to relay_num. Returns (ok, elapsed_seconds, error_str)."""
    target_ip, modbus_addr = _relay_channel(relay_num)
    relay_cmd = _fc05(MOD_ID, modbus_addr, 0x00, 0x00)

    start = time.perf_counter()
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(5.0)
    ok, error = False, ""
    try:
        s.connect((target_ip, MODBUS_PORT))
        s.sendall(relay_cmd)
        response = s.recv(1024)
        ok = len(response) > 0
    except Exception as e:
        error = str(e)
    finally:
        s.close()
    elapsed = time.perf_counter() - start
    return ok, elapsed, error


def time_relay_commands(label, relay_num, count):
    print(f"\n--- {label}: relay {relay_num}, {count} sequential OFF commands ---")
    times = []
    for i in range(count):
        ok, elapsed, error = send_off(relay_num)
        status = "ok" if ok else f"FAILED ({error})" if error else "FAILED (no response)"
        print(f"  [{i + 1:2d}/{count}] {elapsed * 1000:7.1f} ms  {status}")
        times.append(elapsed)
    print(
        f"  min={min(times) * 1000:.1f}ms  max={max(times) * 1000:.1f}ms  "
        f"avg={statistics.mean(times) * 1000:.1f}ms  "
        f"stdev={statistics.pstdev(times) * 1000:.1f}ms"
    )
    return times


def run_ping(label, ip, count):
    print(f"\n--- {label}: ping {ip} x{count} ---")
    result = subprocess.run(
        ["ping", "-n", str(count), "-w", "2000", ip],
        capture_output=True, text=True,
    )
    print(result.stdout)
    if result.returncode != 0:
        print(f"  (ping exited {result.returncode} - packet loss or unreachable)")


def main():
    print("=" * 70)
    print("Module 1 vs Module 2 diagnostic")
    print("=" * 70)
    print(f"Module 1: {MOD_1_IP}  (test relay {MOD_1_TEST_RELAY})")
    print(f"Module 2: {MOD_2_IP}  (test relay {MOD_2_TEST_RELAY})")
    print("Only sending OFF (no-op if already off) - never ON.\n")

    run_ping("Module 1", MOD_1_IP, NUM_PING_PACKETS)
    run_ping("Module 2", MOD_2_IP, NUM_PING_PACKETS)

    mod1_times = time_relay_commands("Module 1", MOD_1_TEST_RELAY, NUM_RELAY_COMMANDS)
    mod2_times = time_relay_commands("Module 2", MOD_2_TEST_RELAY, NUM_RELAY_COMMANDS)

    print("\n" + "=" * 70)
    print("Summary")
    print("=" * 70)
    mod1_avg = statistics.mean(mod1_times) * 1000
    mod2_avg = statistics.mean(mod2_times) * 1000
    print(f"Module 1 avg: {mod1_avg:.1f} ms")
    print(f"Module 2 avg: {mod2_avg:.1f} ms")
    if mod1_avg > mod2_avg * 1.5:
        print(
            "Module 1 is notably slower to ACK than Module 2 - points to a "
            "network path or device-level issue specific to Module 1 "
            "(bad cable/switch port, duplicate IP, firmware/hardware fault)."
        )
    else:
        print(
            "Ack latency is comparable between modules. If physical relay "
            "actuation is still lagging on Module 1 despite that, the "
            "backlog is likely inside Module 1's own firmware queue, after "
            "it has already ack'd the command - a network-level test can't "
            "see that; consider Module 1's own diagnostics or a power cycle."
        )


if __name__ == "__main__":
    main()
