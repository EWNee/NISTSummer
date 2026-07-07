# run_gauges.py
from baritronMensorClasses import BaratronGauge, MensorCPT6100Gauge


def main():
    print("=== Initializing Multi-Gauge Diagnostic Run ===\n")

    # 1. Instantiate the gauges with your specific setups
    # Baratron on COM4 (input 3)
    baratron = BaratronGauge(port_input=3)

    # Mensor on COM1
    mensor = MensorCPT6100Gauge(port="COM1", address="*", native_unit="kpa")

    # 2. Collect Readings
    print("--- Reading Baratron ---")
    b_pressure = baratron.read_pressure()
    if b_pressure is not None:
        print(f"Result: {b_pressure} Torr\n")
    else:
        print("Result: Failed to read Baratron.\n")

    print("--- Reading Mensor CPT6100 ---")
    m_pressure = mensor.read_pressure_torr()
    if m_pressure is not None:
        print(f"Result: {m_pressure:.4f} Torr\n")
    else:
        print("Result: Failed to read Mensor.\n")

    # 3. Quick Comparison (if both succeeded)
    if b_pressure is not None and m_pressure is not None:
        variance = abs(b_pressure - m_pressure)
        print(f"--- Delta Check ---")
        print(f"Difference between gauges: {variance:.4f} Torr")


if __name__ == "__main__":
    main()