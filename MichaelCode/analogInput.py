import nidaqmx

with nidaqmx.Task() as task:
    task.ai_channels.add_ai_voltage_chan("cDAQ1Mod1/ai0") # connect to daq
    
    voltage_reading = task.read() # read voltage
    
    print("-" * 30)
    print(f"Voltage: {voltage_reading:.4f} Volts")
    print("-" * 30)