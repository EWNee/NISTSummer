import pyvisa
import time

VISA_ADDRESS = "ASRL1::INSTR"
BAUD_RATE = 57600
COMMAND = "*?\n"  # Exact command string sent by LabVIEW

print("Opening NI-VISA Resource Manager...")
rm = pyvisa.ResourceManager()

try:
    print(f"Connecting to {VISA_ADDRESS} at {BAUD_RATE} Baud...")
    with rm.open_resource(VISA_ADDRESS) as gauge:
        # Match serial hardware configurations perfectly
        gauge.baud_rate = BAUD_RATE
        gauge.data_bits = 8
        gauge.parity = pyvisa.constants.Parity.none
        gauge.stop_bits = pyvisa.constants.StopBits.one
        
        # We disable automated termination handling so we can read raw bytes manually
        gauge.read_termination = None
        gauge.write_termination = None
        gauge.timeout = 2000  # 2 seconds
        
        print("\nFlushing old driver buffers...")
        gauge.flush(pyvisa.constants.BufferOperation.discard_read_buffer | 
                    pyvisa.constants.BufferOperation.discard_write_buffer)
        time.sleep(0.1)

        print(f"Sending raw command: {repr(COMMAND)}")
        gauge.write(COMMAND)
        
        # Give the physical sensor a moment to think and populate its output buffer
        time.sleep(0.3)
        
        print("Reading response byte-by-byte (LabVIEW Style)...")
        response_bytes = bytearray()
        
        # Loop to read characters dynamically
        for _ in range(50):  # Safety limit so it doesn't loop forever
            try:
                # Read exactly 1 byte at a time
                char = gauge.read_bytes(1)
                if not char:
                    break
                response_bytes.extend(char)
                
                # If we hit a newline or carriage return, we can stop reading
                if char in (b'\n', b'\r'):
                    break
            except pyvisa.VisaIOError:
                # If a single byte read times out, stop looping
                break

        if response_bytes:
            response_string = response_bytes.decode('ascii', errors='ignore').strip()
            print(f"\n-> SUCCESS! Raw Response: '{response_string}'")
            
            try:
                # Mirror LabVIEW data parsing: skip first 2 characters
                cleaned_string = response_string[2:]
                pressure_kpa = float(cleaned_string.strip())
                pressure_inhg = pressure_kpa * 0.2953
                
                print("\n--- MEASUREMENT SUCCESS ---")
                print(f"Pressure: {pressure_kpa:.3f} kPa")
                print(f"Pressure: {pressure_inhg:.4f} In Hg")
                print("---------------------------")
            except ValueError:
                print(f"Could not parse a number from the response: '{response_string}'")
        else:
            print("\n-> Zero bytes returned. The gauge did not reply.")

except pyvisa.VisaIOError as e:
    print(f"\nVISA Connection Error: {e}")