import nidaqmx
from nidaqmx.constants import CurrentUnits

def set_output_current(device_name, channel, current_ma):
    # Convert mA to Amps for the DAQmx driver
    current_amps = current_ma / 1000.0
    
    # Formats to "cDAQ1Mod2/ao0"
    channel_name = f"{device_name}/{channel}"
    
    try:
        # The context manager keeps the task reserved and open
        with nidaqmx.Task() as task:
            # Configure the NI-9266 channel (hardware range is 0.0 to 20.0 mA)
            task.ao_channels.add_ao_current_chan(
                channel_name, 
                min_val=0.0, 
                max_val=0.020,
                units=CurrentUnits.AMPS
            )
            
            # Write data immediately with auto_start=True
            task.write(current_amps, auto_start=True)
            
            print(f"\n[SUCCESS] Outputting {current_ma} mA on {channel_name}.")
            print("Press Enter to stop the output and close the channel...")
            input() 
            
    except nidaqmx.errors.DaqError as e:
        print(f"\n[DAQmx Error]: {e}")
    except Exception as e:
        print(f"\n[Unexpected Error]: {e}")

if __name__ == "__main__":
    # Adjusted to standard NI MAX naming convention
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