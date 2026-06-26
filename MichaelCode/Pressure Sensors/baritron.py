import serial

def read_baratron_pressure(port_input):
    # LabVIEW adds 1 to the input (e.g., 0 -> COM1)
    com_port = f"COM{port_input + 1}" 
    print(f"Attempting to connect to {com_port}...")
    
    try:
        ser = serial.Serial(
            port=com_port,
            baudrate=9600,
            bytesize=serial.SEVENBITS,    
            parity=serial.PARITY_ODD,     
            stopbits=serial.STOPBITS_ONE, 
            timeout=5.0                   # Wait up to 5 seconds for a response
        )
        
        # Flush any junk out of the buffer
        ser.reset_input_buffer()
        
        # Send the command with a Carriage Return (\r)
        command = "?AV1\r"
        ser.write(command.encode('ascii'))
        
        # BETTER READ: Wait specifically for the gauge to return data ending in \r
        # (or stop waiting if 5 seconds pass)
        raw_bytes = ser.read_until(b'\r')
        
        if raw_bytes:
            raw_data = raw_bytes.decode('ascii').strip()
            print(f"Raw string received: '{raw_data}'") # Useful for debugging
            return float(raw_data)
        else:
            print(f"Warning: No response from gauge on {com_port} (Timeout).")
            return None
            
    except serial.SerialException as e:
        print(f"Serial Error: Could not open {com_port}. Is it unplugged or used by another program? \nDetails: {e}")
        return None
    except ValueError:
        print(f"Parsing Error: Could not convert '{raw_data}' to a decimal number.")
        return None
    finally:
        if 'ser' in locals() and ser.is_open:
            ser.close()

# Try running it
# CHANGE THIS NUMBER if your gauge isn't on COM1!
# 0 = COM1, 1 = COM2, 2 = COM3, 3 = COM4, etc.
pressure_reading = read_baratron_pressure(3) 

if pressure_reading is not None:
    print(f"Success! Pressure (Torr): {pressure_reading}")