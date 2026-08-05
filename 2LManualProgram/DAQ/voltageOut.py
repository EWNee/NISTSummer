import nidaqmx

# Configuration
device_channel = "cDAQ1Mod1/ao1"  # Replace with your NI MAX channel name
target_voltage = 3.3              # Output voltage in Volts (-10.0 to +10.0 V)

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