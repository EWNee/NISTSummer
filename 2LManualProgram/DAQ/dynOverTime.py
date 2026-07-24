import nidaqmx

class PressureSensor:
    def __init__(self, channel="cDAQ1Mod1/ai0", sensitivity_mv_per_psi=10.22):
        self.channel = channel
        # Multiplier: Volts -> Torr
        self.multiplier = (1000.0 / sensitivity_mv_per_psi) * 51.71493
        self.offset = 0.0

    def zero(self):
        """Zeroes out current offset voltage."""
        print("Zeroing sensor... please wait...", flush=True)
        with nidaqmx.Task() as task:
            task.ai_channels.add_ai_voltage_chan(self.channel)
            self.offset = task.read()
        print(f"Zero complete! Offset = {self.offset:.4f} V", flush=True)

    def read_torr(self, verbose=True):
        """Reads pressure in Torr and prints the output."""
        with nidaqmx.Task() as task:
            task.ai_channels.add_ai_voltage_chan(self.channel)
            voltage = task.read()
        
        pressure_torr = (voltage - self.offset) * self.multiplier
        
        if verbose:
            print("-" * 30, flush=True)
            print(f"Pressure: {pressure_torr:.2f} Torr", flush=True)
            print("-" * 30, flush=True)
            
        return pressure_torr

# ==========================================
# ACTUAL EXECUTION (Make sure this is here!)
# ==========================================
if __name__ == "__main__":
    print("Script started!", flush=True)
    
    # 1. Instantiate class
    sensor = PressureSensor(channel="cDAQ1Mod1/ai0")
    
    # 2. Zero the offset
    sensor.zero()
    
    # 3. Read and print pressure
    pressure = sensor.read_torr()
    
    print("Script finished!", flush=True)