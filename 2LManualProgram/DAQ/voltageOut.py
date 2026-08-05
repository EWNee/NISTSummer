import nidaqmx

# user inputs target HV voltage (target_kV) ranging from 0 to 15 kV, code converts to lv output (0 to 5.1 V) and writes to NI 9263 ao channel (cDAQ1Mod5/ao0)

# Configuration
device_channel = "cDAQ1Mod5/ao0"  # Replace with your NI MAX channel name
target_kV = 0 # Input voltage in kV
target_voltage = target_kV * (5.1 / 15) # Output voltage in Volts (-10.0 to +10.0 V)         

# Write static voltage
with nidaqmx.Task() as task:
    # NI 9263 range is fixed at -10V to +10V
    task.ao_channels.add_ao_voltage_chan(
        device_channel, 
        min_val=-10.0, 
        max_val=10.0
    )
    
    # Write a single voltage value
    task.write(target_voltage)
    print(f"Set voltage on {device_channel} to {target_voltage} V.")