"""
Standalone diagnostic comparing Module 1 (192.168.1.201) against Module 2
(192.168.1.202), since observed command lag only shows up on Module 1.

Checks three things:
  1. Raw network reachability/latency via the system ping utility (packet
     loss or jitter specific to one module's IP would point to a network/
     cable/switch-port issue, or a duplicate IP on that address).
  2. Real relay ON/OFF toggle round-trip time (connect -> send -> recv ->
     close), sent strictly one at a time, alternating ON/OFF rapidly
     back-to-back (no artificial delay) to mimic quick manual clicking.
  3. Best-effort readback of the coil's actual state via Modbus function
     code 0x01 (Read Coils) immediately after each write. If the board
     supports it, a mismatch between what was just commanded and what reads
     back is direct evidence of a firmware-side queue/backlog, independent
     of network timing.

This WILL physically toggle the two test relays below (real ON/OFF, not
just idempotent OFF) - only run this once you've confirmed it's safe to do
so (nothing load-bearing hooked up to them). Always ends on OFF as a safety
net regardless of the toggle count's parity.
"""
import socket
import statistics
import subprocess
import time

MOD_1_IP = "192.168.1.201"
MOD_2_IP = "192.168.1.202"
MODBUS_PORT = 502
MOD_ID = 1

# Relay (1-32) to use for the toggle test on each module.
MOD_1_TEST_RELAY = 1
MOD_2_TEST_RELAY = 17

NUM_PING_PACKETS = 20
NUM_TOGGLES = 20


def _fc05(unit_id, coil_addr, val_h, val_l):
    header = bytes([0x00, 0x00, 0x00, 0x00, 0x00, 0x06, unit_id])
    addr_h = (coil_addr >> 8) & 0xFF
    addr_l = coil_addr & 0xFF
    payload = bytes([0x05, addr_h, addr_l, val_h, val_l])
    return header + payload


def _fc01(unit_id, start_addr, qty):
    header = bytes([0x00, 0x00, 0x00, 0x00, 0x00, 0x06, unit_id])
    addr_h = (start_addr >> 8) & 0xFF
    addr_l = start_addr & 0xFF
    qty_h = (qty >> 8) & 0xFF
    qty_l = qty & 0xFF
    payload = bytes([0x01, addr_h, addr_l, qty_h, qty_l])
    return header + payload


def _relay_channel(relay_num):
    """Returns (target_ip, modbus_addr) for a 1-based relay number."""
    idx = relay_num - 1
    if idx < 16:
        return MOD_1_IP, idx
    return MOD_2_IP, idx - 16


def send_relay(relay_num, turn_on):
    """Sends ON or OFF to relay_num. Returns (ok, elapsed_seconds, error_str)."""
    target_ip, modbus_addr = _relay_channel(relay_num)
    val_h, val_l = (0xFF, 0x00) if turn_on else (0x00, 0x00)
    relay_cmd = _fc05(MOD_ID, modbus_addr, val_h, val_l)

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


def read_coil(relay_num):
    """Best-effort readback of a single coil via Modbus FC01.

    Returns True/False for the coil's reported state, or None if the read
    failed or the board doesn't support FC01 (e.g. it replies with an
    exception response, function_code | 0x80).
    """
    target_ip, modbus_addr = _relay_channel(relay_num)
    cmd = _fc01(MOD_ID, modbus_addr, 1)
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(5.0)
    try:
        s.connect((target_ip, MODBUS_PORT))
        s.sendall(cmd)
        response = s.recv(1024)
        if len(response) < 10:
            return None
        function_code = response[7]
        if function_code != 0x01:  # includes exception responses (0x81)
            return None
        byte_count = response[8]
        if byte_count < 1:
            return None
        coil_byte = response[9]
        return bool(coil_byte & 0x01)
    except Exception:
        return None
    finally:
        s.close()


def time_toggle_burst(label, relay_num, count, check_readback):
    print(f"\n--- {label}: relay {relay_num}, {count} rapid ON/OFF toggles ---")
    times = []
    mismatches = 0
    for i in range(count):
        turn_on = (i % 2 == 0)
        ok, elapsed, error = send_relay(relay_num, turn_on)
        action = "ON " if turn_on else "OFF"
        status = "ok" if ok else f"FAILED ({error})" if error else "FAILED (no response)"
        line = f"  [{i + 1:2d}/{count}] sent {action} {elapsed * 1000:7.1f} ms  {status}"

        if check_readback and ok:
            readback = read_coil(relay_num)
            if readback is None:
                line += "  read=?"
            else:
                if readback != turn_on:
                    mismatches += 1
                    line += f"  read={'ON ' if readback else 'OFF'} (MISMATCH)"
                else:
                    line += f"  read={'ON ' if readback else 'OFF'} (match)"

        print(line)
        times.append(elapsed)

    send_relay(relay_num, False)  # safety net: always leave it off

    print(
        f"  min={min(times) * 1000:.1f}ms  max={max(times) * 1000:.1f}ms  "
        f"avg={statistics.mean(times) * 1000:.1f}ms  "
        f"stdev={statistics.pstdev(times) * 1000:.1f}ms"
    )
    if check_readback:
        print(f"  readback mismatches: {mismatches}/{count}")
    return times, mismatches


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
    print("Module 1 vs Module 2 diagnostic - real toggle test")
    print("=" * 70)
    print(f"Module 1: {MOD_1_IP}  (test relay {MOD_1_TEST_RELAY})")
    print(f"Module 2: {MOD_2_IP}  (test relay {MOD_2_TEST_RELAY})")
    print("This will physically toggle the two test relays above.\n")

    run_ping("Module 1", MOD_1_IP, NUM_PING_PACKETS)
    run_ping("Module 2", MOD_2_IP, NUM_PING_PACKETS)

    mod1_readback_ok = read_coil(MOD_1_TEST_RELAY) is not None
    mod2_readback_ok = read_coil(MOD_2_TEST_RELAY) is not None
    print(
        f"\nRead-coil (FC01) supported: Module 1={mod1_readback_ok}  "
        f"Module 2={mod2_readback_ok}"
    )

    mod1_times, mod1_mismatches = time_toggle_burst(
        "Module 1", MOD_1_TEST_RELAY, NUM_TOGGLES, mod1_readback_ok
    )
    mod2_times, mod2_mismatches = time_toggle_burst(
        "Module 2", MOD_2_TEST_RELAY, NUM_TOGGLES, mod2_readback_ok
    )

    print("\n" + "=" * 70)
    print("Summary")
    print("=" * 70)
    mod1_avg = statistics.mean(mod1_times) * 1000
    mod2_avg = statistics.mean(mod2_times) * 1000
    print(f"Module 1: avg={mod1_avg:.1f}ms  mismatches={mod1_mismatches}/{NUM_TOGGLES}")
    print(f"Module 2: avg={mod2_avg:.1f}ms  mismatches={mod2_mismatches}/{NUM_TOGGLES}")

    if mod1_readback_ok and mod2_readback_ok and mod1_mismatches > mod2_mismatches:
        print(
            "Module 1 shows more readback mismatches than Module 2 under real "
            "toggling - direct evidence its firmware is queueing writes and "
            "the reported/actual state lags behind commands, independent of "
            "network timing. This would not be fixable from the client side."
        )
    elif mod1_avg > mod2_avg * 1.5:
        print(
            "Module 1 is notably slower under real toggling despite similar "
            "readback accuracy - still points to a Module 1-specific "
            "hardware/firmware issue, just latency-based rather than a "
            "state-tracking bug."
        )
    else:
        print(
            "No clear difference under rapid toggling either. If the lag is "
            "still reproducible by hand but not reproduced here, it may need "
            "an even higher command rate, a longer running duration, or "
            "specific relay(s) to reproduce - try setting MOD_1_TEST_RELAY to "
            "the exact relay you saw the issue on."
        )


if __name__ == "__main__":
    main()
