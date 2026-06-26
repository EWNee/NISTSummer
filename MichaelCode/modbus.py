# Imports
import datetime
import socket
import time

# Setup
mod_1_ip = "192.168.1.201" # module 1 ip address
mod_2_ip = "192.168.1.202" # module 2 ip address
port = 502
mod_id = 1 # internal identifier in modbus

# Functions:
# Log
def log(mod_num, channel, on_off):
    now = datetime.datetime.now()
    timestamp = now.strftime("%Y-%m-%d_%H:%M:%S") + f".{now.microsecond:06d}" # creates timestamp for logging
    log_msg = f"Module {mod_num}, Channel {channel}, {on_off}, {timestamp}" # message the log will output after command sent
    print(f"Log: {log_msg}")

# Relay Activation Code
def fc05(unit_id, coil_addr, val_h, val_l):
    header = bytes([0x00, 0x00, 0x00, 0x00, 0x00, 0x06, unit_id]) # input format, 0x06 tells modbus 6 bits of info coming, unit_id is mod_id
    addr_h = (coil_addr >> 8) & 0xFF # addr_h and addr_l check for if turning relay on or off
    addr_l = coil_addr & 0xFF
    payload = bytes([0x05, addr_h, addr_l, val_h, val_l]) # combines included values
    return header + payload # output in format of header and then payload

# Actual Relay Control
def control_relay(channel_in, control_action):
    if channel_in < 16: # checks if modbus 1
        target_ip = mod_1_ip # sets ip to use
        modbus_addr = channel_in # after determining which relay to activate, this sets that to the modbus address
        mod_num = 1 # module 1 or 2
        channel_label = channel_in + 1 # for displaying, relay counting starts at 1, but python indexing starts at 0
    else: # if not modbus 1, must be 2
        target_ip = mod_2_ip
        modbus_addr = channel_in - 16 # module 2 channels start at 1, not 17, so this makes sure they do
        mod_num = 2
        channel_label = channel_in + 1

    action_str = control_action.upper() # converts command to upper case so commands can be typed in different casings
    
    # Determines Code For If On, Off, or Toggle Typed
    if action_str == "ON": # turns relay on, if relay already on, it does nothing
        value_high = 0xFF
        value_low = 0x00
    elif action_str == "OFF": # turns relay off, if relay already off, it does nothing
        value_high = 0x00
        value_low = 0x00
    elif action_str == "TOGGLE": # if something is on, toggle turns it off, if something is off, toggle turns it on
        value_high = 0x55
        value_low = 0x00
    else:
        print(f"Invalid Action: {control_action}") # makes sure someone only types on, off, or toggle
        return False

    # Build Actual Relay Command
    relay_cmd = fc05(mod_id, modbus_addr, value_high, value_low)

    # Sockets
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM) # tells computer how to connect to modbus
    s.settimeout(5.0) # prevents computer from getting stuck if no modbus detected
    
    # Send Data To Modbus
    try:
        s.connect((target_ip, port)) # connect to modbus
        
        # Activate Relay
        s.sendall(relay_cmd) # send relay command
        response = s.recv(1024) # receive confirmation from modbus
        
        if len(response) > 0:
            log(mod_num, channel_label, action_str) # log response
            return True
        else:
            print(f"Error: Module {mod_num} did not respond") # if no response received
            return False
            
    except Exception as e:
        print(f"Error: could not connect to modbus: {e}") # if trying to connect or send failed
        return False
    finally:
        s.close() # close socket

# Main Loop
if __name__ == "__main__":
    print("--- User Input Activated ---")
    print("Type your command in this format: TURN ON 2 , Turn Off 2 , or turn toggle 2\n")
    
    while True:
        user_input = input("Enter Command >> ").strip() # user input line, strip() removes all extra spaces
        
        if user_input.upper() in ["EXIT", "QUIT"]:
            print("Closing Program") # if exit or quit typed, end the program
            break
            
        if not user_input: # if enter hit without typing anything, new line
            continue
        
        # Main Action
        try:
            parts = user_input.strip().split() # remove extra spaces and split input into parts

            if len(parts) != 3 or parts[0].upper() != "TURN": # if 3 different entries such as words or numbers are not typed, or if turn not typed as first entry, new line
                print("Error: Incorrect format! Type: TURN [ON/OFF/TOGGLE] [1-32]")
                continue
            
            action = parts[1].upper() # sets second entry as action (on, off, or toggle)
            relay_number = int(parts[2]) # sets third entry as relay_number
            
            if action not in ["ON", "OFF", "TOGGLE"]: # if second entry not on off or toggle, new line
                print("Error: Action must be ON, OFF, or TOGGLE")
                continue

            if relay_number < 1 or relay_number > 32: # if relay number not between 1 and 32, new line
                print("Error: Relay number must be between 1 and 32")
                continue
                
            py_index = relay_number - 1 # sets relay number to python indexing
            control_relay(channel_in = py_index, control_action = action)
            print("-" * 50)
            
        except ValueError:
            print("Error: Relay number must be a whole number")
        except Exception as e:
            print(f"An unexpected error occurred: {e}")