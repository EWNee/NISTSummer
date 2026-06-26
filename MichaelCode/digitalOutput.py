import nidaqmx
import time

def test_relay_module(slot, channel):
    # Construct the channel path (e.g., cDAQ1Mod1/port0/line0)
    # Most relay modules use 'port0/lineX'
    channel_name = f"cDAQ1{slot}/port0/line{channel}"
    
    try:
        with nidaqmx.Task() as task:
            # Create a digital output channel
            task.do_channels.add_do_chan(channel_name)
            
            print(f"Testing {channel_name}...")
            
            # Turn the relay ON (Close the circuit)
            print("Closing relay (expecting a CLICK)...")
            task.write(True)
            print("Relay is now CLOSED. Check for continuity/0 Ohms.")
            time.sleep(5) # Wait 5 seconds to test
            
            # Turn the relay OFF (Open the circuit)
            print("Opening relay (expecting a CLICK)...")
            task.write(False)
            print("Relay is now OPEN. Check for 'OL'/Infinite Ohms.")
            time.sleep(2)
            
            print("Test complete.")
            
    except Exception as e:
        print(f"An error occurred: {e}")

if __name__ == "__main__":
    # Change 'Mod1' to match the slot where your 9482 is plugged in
    target_slot = "Mod4" 
    target_line = 0 # 0, 1, 2, or 3
    
    test_relay_module(target_slot, target_line)