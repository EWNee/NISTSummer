import nidaqmx

def set_output_current(slot, channel, current_ma):
    # Convert mA to Amps for the DAQmx driver
    current_amps = current_ma / 1000.0
    channel_name = f"cDAQ1{slot}/{channel}"
    
    try:
        with nidaqmx.Task() as task:
            # Configure the Analog Output channel for Current
            task.ao_channels.add_ao_current_chan(channel_name, min_val=0.004, max_val=0.020)
            
            # Write the current
            task.write(current_amps)
            
            print(f"Successfully outputting {current_ma}mA on {channel_name}.")
            print("Press Enter to stop the output.")
            input() 
            
    except Exception as e:
        print(f"An error occurred: {e}")

if __name__ == "__main__":
    # 9266 is in Slot 2 (Mod2)
    target_slot = "Mod2"
    target_chan = "ao0"
    
    try:
        val = float(input("Enter current in mA (between 4.0 and 20.0): "))
        set_output_current(target_slot, target_chan, val)
    except ValueError:
        print("Please enter a valid number.")