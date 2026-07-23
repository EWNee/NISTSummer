"""Interactive calibration routine for the Baratron / Mensor / Omega gauges.

Steps the user through a series of pressure points starting from vacuum.
At each step the user manually adjusts the system pressure to wherever
they like, waits for it to reach equilibrium, and confirms when ready;
readings are then pulled from every gauge that is connected. No exact
pressure targets are prescribed - actual pressure values come from the
gauges themselves. Once all steps are collected, each gauge is linearly
fit against the Baratron (treated as the reference standard) and
the results are plotted and saved.
"""

import concurrent.futures
import csv
import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import matplotlib.pyplot as plt

from baritronMensorClasses import BaratronGauge, MensorCPT6100Gauge, OmegaGauge

BASE_DIR = Path(__file__).resolve().parent.parent  # 2LManualProgram/
sys.path.insert(0, str(BASE_DIR / "Modbus"))

from modbus import control_relay  # noqa: E402

REFERENCE_NAME = "Baratron"

# Relay numbers (1-32, see GUI/control_gui.py RELAY_LABELS) for the solenoid
# valves that are opened by default before calibration starts.
DEFAULT_VALVE_RELAYS = {
    "SPTV": 11,
    "PVV": 12,
    "LIPV": 13,
}


def prompt_int(message, minimum=2):
    while True:
        raw = input(message).strip()
        try:
            value = int(raw)
        except ValueError:
            print("Please enter a whole number.")
            continue
        if value < minimum:
            print(f"Please enter a value >= {minimum}.")
            continue
        return value


def prompt_relay_numbers():
    """Asks which relays (solenoid valves) to open before calibration.

    Returns a list of relay numbers (1-32).
    """
    default_desc = ", ".join(f"{name} ({num})" for name, num in DEFAULT_VALVE_RELAYS.items())
    choice = input(
        f"\nOpen default valves {default_desc}? [Y/n], or enter custom relay "
        "numbers (comma-separated, 1-32), or 'none': "
    ).strip()

    if choice == "" or choice.lower() == "y":
        return list(DEFAULT_VALVE_RELAYS.values())
    if choice.lower() in ("n", "none"):
        return []

    relay_numbers = []
    for part in choice.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            num = int(part)
        except ValueError:
            print(f"Ignoring invalid relay number: {part}")
            continue
        if 1 <= num <= 32:
            relay_numbers.append(num)
        else:
            print(f"Ignoring out-of-range relay number: {num}")
    return relay_numbers


def open_valves(relay_numbers):
    """Turns on the given relays (1-32). Returns the ones that succeeded."""
    opened = []
    for relay_num in relay_numbers:
        if control_relay(channel_in=relay_num - 1, control_action="ON"):
            print(f"[Relay {relay_num}] Opened.")
            opened.append(relay_num)
        else:
            print(f"[Relay {relay_num}] Failed to open.")
    return opened


def close_valves(relay_numbers):
    """Turns off the given relays (1-32)."""
    for relay_num in relay_numbers:
        if not control_relay(channel_in=relay_num - 1, control_action="OFF"):
            print(f"[Relay {relay_num}] Failed to close.")


def read_all_gauges(gauges):
    """Reads every gauge in `gauges` (dict name -> object) concurrently.

    Returns a dict name -> pressure (Torr) or None on failure.
    """
    readers = {
        "Baratron": lambda g: g.read_pressure(),
        "Mensor": lambda g: g.read_pressure_torr(),
        "Omega": lambda g: g.read_pressure(),
    }

    results = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(gauges)) as executor:
        futures = {
            name: executor.submit(readers[name], gauge)
            for name, gauge in gauges.items()
        }
        for name, future in futures.items():
            try:
                results[name] = future.result()
            except Exception as e:
                print(f"[{name}] Read failed: {e}")
                results[name] = None
    return results


def _run_calibration(num_steps):
    print("\nInitializing gauges...")
    gauges = {
        "Baratron": BaratronGauge(port_input=3),
        "Mensor": MensorCPT6100Gauge(port="COM1", address="*", native_unit="kpa"),
    }
    try:
        gauges["Omega"] = OmegaGauge(camera_index=1)
    except Exception as e:
        print(f"[Omega] Not available, skipping: {e}")

    gauge_names = list(gauges.keys())
    readings = {name: [] for name in gauge_names}

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_file = f"calibration_data_{timestamp}.csv"

    try:
        with open(csv_file, mode="w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=["Step"] + gauge_names)
            writer.writeheader()

            for i in range(1, num_steps + 1):
                input(
                    f"\nStep {i}/{num_steps}: adjust system to the next pressure point, "
                    "wait for it to reach equilibrium, then press Enter to record..."
                )
                result = read_all_gauges(gauges)

                for name in gauge_names:
                    print(f"  {name}: {result[name]}")
                    readings[name].append(result[name])

                writer.writerow({"Step": i, **result})
                f.flush()
    finally:
        if "Omega" in gauges:
            gauges["Omega"].release()

    print(f"\nRaw data saved to {csv_file}")

    # --- Fit each gauge against the reference gauge ---
    if REFERENCE_NAME not in gauge_names:
        print(f"\nReference gauge '{REFERENCE_NAME}' unavailable; skipping fits.")
        return

    reference_readings = readings[REFERENCE_NAME]
    other_names = [name for name in gauge_names if name != REFERENCE_NAME]

    fits = {}
    plot_cols = len(other_names)
    fig, axes = plt.subplots(1, max(plot_cols, 1), figsize=(6 * max(plot_cols, 1), 5), squeeze=False)
    axes = axes[0]

    for ax, name in zip(axes, other_names):
        pairs = [
            (ref, val)
            for ref, val in zip(reference_readings, readings[name])
            if ref is not None and val is not None
        ]
        if len(pairs) < 2:
            print(f"\n[{name}] Not enough valid points to fit.")
            ax.set_title(f"{name} vs {REFERENCE_NAME} (insufficient data)")
            continue

        ref_vals, gauge_vals = zip(*pairs)
        ref_vals = np.array(ref_vals)
        gauge_vals = np.array(gauge_vals)

        slope, intercept = np.polyfit(ref_vals, gauge_vals, 1)
        fit_line = slope * ref_vals + intercept
        residuals = gauge_vals - fit_line
        ss_res = np.sum(residuals ** 2)
        ss_tot = np.sum((gauge_vals - np.mean(gauge_vals)) ** 2)
        r_squared = 1 - ss_res / ss_tot if ss_tot > 0 else 1.0

        fits[name] = {"slope": slope, "intercept": intercept, "r_squared": r_squared}
        print(
            f"\n[{name}] {name} = {slope:.6f} * {REFERENCE_NAME} + {intercept:.6f} "
            f"(R^2 = {r_squared:.6f})"
        )

        ax.scatter(ref_vals, gauge_vals, label="Measured", color="tab:blue")
        fit_x = np.linspace(ref_vals.min(), ref_vals.max(), 100)
        ax.plot(fit_x, slope * fit_x + intercept, color="tab:red", label="Linear fit")
        ax.set_xlabel(f"{REFERENCE_NAME} (Torr)")
        ax.set_ylabel(f"{name} (Torr)")
        ax.set_title(f"{name} vs {REFERENCE_NAME}\ny={slope:.4f}x+{intercept:.4f}, R^2={r_squared:.4f}")
        ax.legend()
        ax.grid(True)

    fig.tight_layout()
    plot_file = f"calibration_plot_{timestamp}.png"
    fig.savefig(plot_file)
    print(f"\nPlot saved to {plot_file}")

    fit_file = f"calibration_fit_{timestamp}.json"
    with open(fit_file, "w", encoding="utf-8") as f:
        json.dump({"reference": REFERENCE_NAME, "fits": fits}, f, indent=2)
    print(f"Fit coefficients saved to {fit_file}")

    plt.show()


def main():
    print("=== Gauge Cross-Calibration ===\n")

    num_steps = prompt_int(
        "Enter the number of pressure steps to sample (starting from vacuum): "
    )

    relay_numbers = prompt_relay_numbers()
    opened_relays = open_valves(relay_numbers) if relay_numbers else []

    try:
        _run_calibration(num_steps)
    finally:
        if opened_relays:
            print("\nClosing valves...")
            close_valves(opened_relays)


if __name__ == "__main__":
    main()
