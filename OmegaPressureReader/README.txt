Created by Summer Intern, Benjamin A. Smith, on 6/25/2026 for use with OMEGA static pressure sensor in combustion chamber test setup.
USB camera + coordinate patch for each segment - brightness in sample around coordinate patch is taken and compared against a threshold to determine if the segment is ON.
ON segemnts are compiled and converted into a numeric output (XXX.XX Torr).

Previous program had trouble when segments were partially lit (slow seven segment display), implemented area-averaging and relative threshold between segments to fix.
Physical fix: remove lighting from camera and set camera-display apparatus in a dark box.

Useage instructions:
1. set DEBUG to true, place camera in apparatus
2. Place each dot onto its respective segment. Mouse click prints cursor's position to terminal.
3. confirm program returns accurate values.
4. press 'r' to read pressure, or call the script in a separate program (where it will return the pressure in Torr as a float).
5. set polling rate in the separate program (e.g. in a loop).

INPUT PARAMETERS:
- SEGMENT_COORDS: 35 (5 x 7) coordinates for each segment.
- REL_THRESHOLD: fix for dim segments, threshold for dim segments relative to confirmed lit segments.
- MIN_ON_BRIGHTNESS: threshold for an entire digit to be ON/OFF.
- SAMPLE_RADIUS: area around pixel to check.
- DEBUG: T/F, places green/red dots on camera output for coordinate placement purposes and allows prints cursor location.