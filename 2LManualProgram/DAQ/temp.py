import time
import nidaqmx
from nidaqmx.constants import RTDType, ResistanceConfiguration, TemperatureUnits

# Update this to match your device name in NI MAX (e.g., "cDAQ1Mod1/ai0" or "Dev1/ai0")
CHANNEL_NAME = "cDAQ1Mod1/ai0"

def test_rtd_reading():
    try:
        with nidaqmx.Task() as task:
            # Configure 4-wire RTD channel (CHANNEL_NAME passed directly)
            task.ai_channels.add_ai_rtd_chan(
                CHANNEL_NAME,                                        # Physical channel passed positionally
                min_val=-50.0,                                       # Minimum expected temp (°C)
                max_val=200.0,                                       # Maximum expected temp (°C)
                units=TemperatureUnits.DEG_C,                        # Temperature unit
                rtd_type=RTDType.PT_3851,                            # Standard DIN Pt100 curve
                resistance_config=ResistanceConfiguration.FOUR_WIRE, # 4-Wire Configuration
                r_0=100.0                                            # Nominal resistance (100 Ω for Pt100)
            )

            print(f"--- Testing RTD on {CHANNEL_NAME} ---")
            print("Press Ctrl+C to exit.\n")

            while True:
                # Read a single temperature value
                temperature = task.read()
                print(f"Current Temperature: {temperature:.2f} °C")
                time.sleep(1.0)

    except nidaqmx.DaqError as e:
        print(f"\n[DAQmx Error]: {e}")
    except KeyboardInterrupt:
        print("\nTest stopped by user.")

if __name__ == "__main__":
    test_rtd_reading()