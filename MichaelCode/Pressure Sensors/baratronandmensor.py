import serial

# ==========================================
# CONFIGURATION
# ==========================================
# Locked to 'kpa' based on your sensor's output
MENSOR_NATIVE_UNIT = "kpa"

# Conversion multipliers to get to Torr
TO_TORR_MULTIPLIERS = {
    "psi": 51.714932572,
    "bar": 750.0616827,
    "kpa": 7.500616827,
    "atm": 760.0,
    "torr": 1.0,
}


def read_baratron_pressure(port_input):
    """Queries an MKS Baratron pressure gauge and returns the float reading in Torr."""
    com_port = f"COM{port_input + 1}"
    print(f"[Baratron] Attempting to connect to {com_port}...")

    serial_settings = {
        "port": com_port,
        "baudrate": 9600,
        "bytesize": serial.SEVENBITS,
        "parity": serial.PARITY_ODD,
        "stopbits": serial.STOPBITS_ONE,
        "timeout": 5.0,
    }

    raw_data = ""
    try:
        with serial.Serial(**serial_settings) as ser:
            ser.reset_input_buffer()

            command = "?AV1\r"
            ser.write(command.encode("ascii"))

            raw_bytes = ser.read_until(b"\r")

            if raw_bytes:
                raw_data = raw_bytes.decode("ascii").strip()
                print(f"[Baratron] Raw string received: '{raw_data}'")
                return float(raw_data)
            else:
                print(
                    f"[Baratron] Warning: No response from gauge on {com_port} (Timeout)."
                )
                return None

    except serial.SerialException as e:
        print(
            f"[Baratron] Serial Error: Could not open {com_port}.\nDetails: {e}"
        )
        return None
    except ValueError:
        print(
            f"[Baratron] Parsing Error: Could not convert '{raw_data}' to a decimal number."
        )
        return None


def read_cpt6100_raw(port="COM1", address="*"):
    """Queries a Mensor CPT6100 pressure transducer and returns its raw float reading."""
    print(f"[Mensor] Attempting to connect to {port}...")

    serial_settings = {
        "port": port,
        "baudrate": 57600,
        "bytesize": serial.EIGHTBITS,
        "parity": serial.PARITY_NONE,
        "stopbits": serial.STOPBITS_ONE,
        "timeout": 1.5,
    }

    try:
        with serial.Serial(**serial_settings) as ser:
            ser.reset_input_buffer()
            ser.reset_output_buffer()

            command = f"#{address}?\r"
            ser.write(command.encode("ascii"))

            response_bytes = ser.readline()

            if not response_bytes:
                print(f"[Mensor] Warning: Sensor did not reply on {port}.")
                return None

            response_str = response_bytes.decode("ascii").strip()
            parts = response_str.split()

            if len(parts) >= 2:
                return float(parts[1])
            else:
                print(f"[Mensor] Error: Malformed string received: {response_str}")
                return None

    except serial.SerialException as se:
        print(f"[Mensor] Serial Connection error: {se}")
        return None
    except ValueError:
        print(f"[Mensor] Parsing Error: Could not convert output to float.")
        return None


# ==========================================
# EXECUTION BLOCK
# ==========================================
if __name__ == "__main__":
    print("--- Starting Gauge Readings ---\n")

    # 1. Read from the Baratron Gauge (COM4)
    baratron_pressure = read_baratron_pressure(port_input=3)

    if baratron_pressure is not None:
        print(f"-> Baratron Success! Pressure (Torr): {baratron_pressure}\n")
    else:
        print("-> Baratron reading failed.\n")

    print("-" * 40)

    # 2. Read from the Mensor CPT6100 Gauge (COM1)
    mensor_raw_value = read_cpt6100_raw(port="COM1", address="*")

    if mensor_raw_value is not None:
        # Look up kPa multiplier (7.500616827)
        unit_key = MENSOR_NATIVE_UNIT.lower().strip()
        multiplier = TO_TORR_MULTIPLIERS.get(unit_key, 1.0)

        # Calculate final Torr value
        mensor_pressure_torr = mensor_raw_value * multiplier

        print(f"-> Mensor Raw Reading: {mensor_raw_value} kPa")
        print(f"-> Mensor Success! Pressure (Torr): {mensor_pressure_torr:.4f}\n")
    else:
        print("-> Mensor reading failed.\n")

    print("--- Readings Completed ---")