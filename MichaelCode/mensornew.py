import serial


def read_cpt6100(port="COM1", address="*"):
    """Queries a Mensor CPT6100 pressure transducer once and returns the float reading."""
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

            # Command syntax: #X?<cr>
            command = f"#{address}?\r"
            ser.write(command.encode("ascii"))

            # Read response
            response_bytes = ser.readline()

            if not response_bytes:
                print("[Warning] Timeout: Sensor did not reply.")
                return None

            response_str = response_bytes.decode("ascii").strip()
            parts = response_str.split()

            if len(parts) >= 2:
                return float(parts[1])
            else:
                print(f"[Error] Malformed string received: {response_str}")
                return None

    except serial.SerialException as se:
        print(f"[Serial Exception] Connection error: {se}")
        return None
    except ValueError:
        print(f"[Parsing Error] Could not convert output to float.")
        return None


if __name__ == "__main__":
    # Execute a single read and print the output
    pressure = read_cpt6100(port="COM1", address="*")

    if pressure is not None:
        print(pressure)