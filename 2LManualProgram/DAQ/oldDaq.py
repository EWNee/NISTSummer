import nidaqmx
import time

def read_daq_data():
    # 'with' ensures the DAQ task safely closes even if the script crashes
    with nidaqmx.Task() as task:
        try:
            # 1. Configure the channel you want to read.
            # "Dev1/ai0" means Device 1, Analog Input 0. Change 'ai0' to whatever pin you are wired into!
            task.ai_channels.add_ai_voltage_chan("Dev1/ai0")
            
            print("Successfully connected to NI USB-6259 (Dev1)!")
            print("Reading voltage data... Press Ctrl+C to stop.\n")
            
            # 2. Continuous read loop
            while True:
                # Read a single scalar value from the channel
                voltage_reading = task.read()
                
                # Print the output (overwriting the line so it doesn't flood your screen)
                print(f"Current Reading: {voltage_reading:.4f} V", end="\r")
                
                # Pause for 100ms between reads so it doesn't max out your CPU
                time.sleep(0.1)
                
        except nidaqmx.errors.DaqError as e:
            print(f"\nNI-DAQmx Error occurred: {e}")
        except KeyboardInterrupt:
            print("\n\nReading stopped by user.")

if __name__ == "__main__":
    read_daq_data()