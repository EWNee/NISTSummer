import nidaqmx
from nidaqmx.constants import CurrentUnits

def set_output_current(device_name, channel, current_ma):
    # Convert mA to Amps for the DAQmx driver
    current_amps = current_ma / 1000.0
    
    # Properly formats to "Mod2/ao0" (or "cDAQ1Mod2/ao0" depending on NI MAX)
    channel_name = f"{device_name}/{channel}"
    
    try:
        # We explicitly manage the task to keep the current held open
        with nidaqmx.Task() as task:
            # Configure the Analog Output channel for Current
            task.ao_channels.add_ao_current_chan(
                channel_name, 
                min_val=0.004, 
                max_val=0.020,
                units=CurrentUnits.AMPS
            )
            
            # Explicitly start the task hardware generation
            task.start()
            
            # Write the current (auto_start=False since we already started it)
            task.write(current_amps, auto_start=False)
            
            print(f"\n[SUCCESS] Outputting {current_ma} mA on {channel_name}.")
            print("Press Enter to stop the output and close the channel...")
            input() 
            
            # Stop explicitly before exiting context
            task.stop()
            
    except nidaqmx.errors.DaqError as e:
        print(f"\n[DAQmx Error]: {e}")
    except Exception as e:
        print(f"\n[Unexpected Error]: {e}")

if __name__ == "__main__":
    # Check NI MAX: Change to "cDAQ1Mod2" if NI appended the chassis name!
    target_device = "cDAQ1Mod2"
    target_chan = "ao0"
    
    try:
        val = float(input("Enter current in mA (between 4.0 and 20.0): "))
        if 4.0 <= val <= 20.0:
            set_output_current(target_device, target_chan, val)
        else:
            print("Value out of range! Please enter a value between 4.0 and 20.0 mA.")
    except ValueError:
        print("Please enter a valid numeric number.")