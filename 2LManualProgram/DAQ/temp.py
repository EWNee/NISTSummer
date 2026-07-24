import time
import nidaqmx
from nidaqmx.constants import (
    ExcitationSource,
    ResistanceConfiguration,
    RTDType,
    TemperatureUnits,
)


def read_rtd_on_demand():
    # Setup channel parameters matching the test panel
    channel_name = "cDAQ1Mod3/ai0"
    min_val = 0.0  # Min Input Limit (°F)
    max_val = 100.0  # Max Input Limit (°F)
    r0 = 100.0  # Resistance at 0°C (Ohms)
    iex_val = 0.001  # Current Excitation Value (1 mA)
    samples_to_read = 5  # Samples To Read
    rate_hz = 1.0  # Sampling Rate (1 Hz = 1 sec delay)

    with nidaqmx.Task() as task:
        # Configure RTD Analog Input Channel
        task.ai_channels.add_ai_rtd_chan(
            physical_channel=channel_name,
            name_to_assign_to_channel="",
            min_val=min_val,
            max_val=max_val,
            units=TemperatureUnits.DEG_F,
            rtd_type=RTDType.PT_3851,
            resistance_config=ResistanceConfiguration.FOUR_WIRE,
            current_excit_source=ExcitationSource.INTERNAL,
            current_excit_val=iex_val,
            r_0=r0,
        )

        print(f"Reading {samples_to_read} samples 'On Demand' from {channel_name}...\n")

        # Replicate "On Demand" software-timed sampling loop (1 Hz)
        for i in range(samples_to_read):
            temp_f = task.read()
            print(f"Sample {i + 1}: {temp_f:.4f} °F")

            if i < samples_to_read - 1:
                time.sleep(1.0 / rate_hz)


if __name__ == "__main__":
    read_rtd_on_demand()