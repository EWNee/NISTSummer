import serial


class BaratronGauge:
    """Interface for an MKS Baratron pressure gauge via serial communication."""

    def __init__(self, port_input: int):
        """Initializes the Baratron gauge with its specific serial configurations.

        :param port_input: Zero-indexed COM port offset (e.g., 3 maps to COM4)
        """
        self.com_port = f"COM{port_input + 1}"
        self.serial_settings = {
            "port": self.com_port,
            "baudrate": 9600,
            "bytesize": serial.SEVENBITS,
            "parity": serial.PARITY_ODD,
            "stopbits": serial.STOPBITS_ONE,
            "timeout": 5.0,
        }

    def read_pressure(self):
        """Queries the Baratron gauge and returns the float reading in Torr."""
        print(f"[Baratron] Attempting to connect to {self.com_port}...")
        raw_data = ""

        try:
            with serial.Serial(**self.serial_settings) as ser:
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
                        f"[Baratron] Warning: No response from gauge on {self.com_port} (Timeout)."
                    )
                    return None

        except serial.SerialException as e:
            print(
                f"[Baratron] Serial Error: Could not open {self.com_port}.\nDetails: {e}"
            )
            return None
        except ValueError:
            print(
                f"[Baratron] Parsing Error: Could not convert '{raw_data}' to a decimal number."
            )
            return None


class MensorCPT6100Gauge:
    """Interface for a Mensor CPT6100 pressure transducer via serial communication."""

    # Built-in unit conversion factors to Torr
    TO_TORR_MULTIPLIERS = {
        "psi": 51.714932572,
        "bar": 750.0616827,
        "kpa": 7.500616827,
        "atm": 760.0,
        "torr": 1.0,
    }

    def __init__(self, port: str = "COM1", address: str = "*", native_unit: str = "kpa"):
        """Initializes the Mensor gauge with its hardware configurations."""
        self.port = port
        self.address = address
        self.native_unit = native_unit.lower().strip()
        self.serial_settings = {
            "port": self.port,
            "baudrate": 57600,
            "bytesize": serial.EIGHTBITS,
            "parity": serial.PARITY_NONE,
            "stopbits": serial.STOPBITS_ONE,
            "timeout": 1.5,
        }

    def read_raw(self):
        """Queries the Mensor transducer and returns its raw float reading."""
        print(f"[Mensor] Attempting to connect to {self.port}...")

        try:
            with serial.Serial(**self.serial_settings) as ser:
                ser.reset_input_buffer()
                ser.reset_output_buffer()

                command = f"#{self.address}?\r"
                ser.write(command.encode("ascii"))

                response_bytes = ser.readline()

                if not response_bytes:
                    print(f"[Mensor] Warning: Sensor did not reply on {self.port}.")
                    return None

                response_str = response_bytes.decode("ascii").strip()
                parts = response_str.split()

                if len(parts) >= 2:
                    return float(parts[1])
                else:
                    print(
                        f"[Mensor] Error: Malformed string received: {response_str}"
                    )
                    return None

        except serial.SerialException as se:
            print(f"[Mensor] Serial Connection error: {se}")
            return None
        except ValueError:
            print(f"[Mensor] Parsing Error: Could not convert output to float.")
            return None

    def read_pressure_torr(self):
        """Reads the raw pressure and automatically converts it to Torr."""
        raw_value = self.read_raw()
        if raw_value is None:
            return None

        multiplier = self.TO_TORR_MULTIPLIERS.get(self.native_unit, 1.0)
        return raw_value * multiplier


# ==========================================
# EXECUTION BLOCK
# ==========================================
if __name__ == "__main__":
    print("--- Starting Gauge Readings (Class-Based) ---\n")

    # 1. Initialize and read from the Baratron Gauge (COM4)
    baratron = BaratronGauge(port_input=3)
    baratron_pressure = baratron.read_pressure()

    if baratron_pressure is not None:
        print(f"-> Baratron Success! Pressure (Torr): {baratron_pressure}\n")
    else:
        print("-> Baratron reading failed.\n")

    print("-" * 40)

    # 2. Initialize and read from the Mensor CPT6100 Gauge (COM1)
    mensor = MensorCPT6100Gauge(port="COM1", address="*", native_unit="kpa")
    mensor_pressure_torr = mensor.read_pressure_torr()

    if mensor_pressure_torr is not None:
        print(f"-> Mensor Success! Pressure (Torr): {mensor_pressure_torr:.4f}\n")
    else:
        print("-> Mensor reading failed.\n")

    print("--- Readings Completed ---")