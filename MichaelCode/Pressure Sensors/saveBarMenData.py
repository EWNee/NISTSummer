import concurrent.futures
import csv
import os
from datetime import datetime
from baritronMensorClasses import BaratronGauge, MensorCPT6100Gauge


def main():
    print("=== Initializing Fast Multi-Gauge Diagnostic Run ===\n")

    # 1. Instantiate the gauges
    baratron = BaratronGauge(port_input=3)
    mensor = MensorCPT6100Gauge(port="COM1", address="*", native_unit="kpa")

    # 2. Collect Readings Concurrently (Parallelize I/O wait times)
    print("--- Reading Gauges Concurrently ---")
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        # Fire off both read commands at the exact same time
        future_baratron = executor.submit(baratron.read_pressure)
        future_mensor = executor.submit(mensor.read_pressure_torr)

        # Retrieve results as soon as they complete
        b_pressure = future_baratron.result()
        m_pressure = future_mensor.result()

    # 3. Quick Calculation
    variance = (
        abs(b_pressure - m_pressure)
        if (b_pressure is not None and m_pressure is not None)
        else None
    )

    # 4. Print results to console
    print(
        f"Baratron: {f'{b_pressure} Torr' if b_pressure is not None else 'FAILED'}"
    )
    print(
        f"Mensor:   {f'{m_pressure:.4f} Torr' if m_pressure is not None else 'FAILED'}"
    )
    if variance is not None:
        print(f"Delta:    {variance:.4f} Torr\n")

    # 5. Save to CSV (Appends to file; creates file + headers if it doesn't exist)
    csv_file = "gauge_readings.csv"
    file_exists = os.path.isfile(csv_file)

    # High-precision timestamp (includes milliseconds)
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]

    payload = {
        "Timestamp": timestamp,
        "Baratron_Torr": b_pressure,
        "Mensor_Torr": (
            round(m_pressure, 4) if m_pressure is not None else None
        ),
        "Delta_Torr": round(variance, 4) if variance is not None else None,
    }

    try:
        with open(csv_file, mode="a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=payload.keys())
            if not file_exists:
                writer.writeheader()  # Only write header on the very first run
            writer.writerow(payload)
        print(f"--> Successfully saved data to {csv_file}")
    except Exception as e:
        print(f"--> Error saving to CSV: {e}")


if __name__ == "__main__":
    main()