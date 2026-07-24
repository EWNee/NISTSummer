
import nidaqmx

sens_mult = 1000/10.22
psi2tor = 51.7149326

with nidaqmx.Task() as task:
    task.ai_channels.add_ai_voltage_chan("cDAQ1Mod1/ai0") # connect to daq
    
    voltage_reading = task.read() # read voltage

    press_psi = voltage_reading * sens_mult
    press_torr = press_psi * psi2tor
    
    print("-" * 30)
    print(f"Pressure: {press_torr:.4f} Torr")
    print("-" * 30)