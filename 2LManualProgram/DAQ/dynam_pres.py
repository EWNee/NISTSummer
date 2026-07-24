import nidaqmx

SENSITIVITY_MV_PER_PSI = 10.22
PSI_TO_TORR = 51.71493
MULTIPLIER_TORR = (1000.0 / SENSITIVITY_MV_PER_PSI) * PSI_TO_TORR

with nidaqmx.Task() as task:
    task.ai_channels.add_ai_voltage_chan("cDAQ1Mod1/ai0")
    
    # Read ambient baseline voltage offset
    voltage_offset = task.read() 
    
    # Read actual signal and subtract offset
    raw_voltage = task.read()
    corrected_voltage = raw_voltage - voltage_offset
    
    dynamic_pressure_torr = corrected_voltage * MULTIPLIER_TORR
    
    print(f"Baseline Offset: {voltage_offset * 1000:.2f} mV")
    print(f"Dynamic Pressure Change: {dynamic_pressure_torr:.2f} Torr")