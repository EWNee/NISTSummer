gonna yap about random things for you to do/other knowledge here. i'm sure i'm leaving some gaps, if there's anything you can't figure out, you have my number, feel free to reach out.

To start, here's a list of some remaining action items Greg gave me and my notes on them:

1.	Add four temperature probes and label them: Water bottle, chamber, room air, heated water line
        No implementation yet, you probably know more than me on how to implement this
2.	Add to refrigerant name table, a column for regulated pressure (yes/no) and  vapor pressure of each refrigerant at 23 C.
        Handle this as just an input for upstream pressure of each gas in the "equivalence sweep" tab - create a lookup table to figure out how to scale the filling procedure based on this upstream pressure.
3.	Adjust pressure step according to Pchamber-Pbottle and equation.
        Greg has this equation - as pressure in chamber rises, the pressure differential decreases and filling rate slows. Not sure how necessary this is if you have a dialed-in filling controls scheme, but worth looking into.
4.	DAS input for presence of Hood vacuum
        He's asked all of us to do this before, it's the hockey-puck looking thing. Primarily a hardware issue to figure out, should be trivial to implement in code.
5.	Output to a file the actual pressures achieved with the mixing program, not just the target values
        This is in reference to the mixing volume test tab I have (just barely implemented btw, not validated/tested). I believe it already does this, but double check.
6.	Send voltage to DAS to set the HVPS capacitor charging voltage.
        Already done.
7.	Read voltage input from voltage divider on the charging capacitor.
        Not done - primarily a hardware issue, work with Greg/whoever to figure out where that data stream is coming from.
8.	Read room P(ambient) from MAK’s lab on internet and check with value given by Baratron, Mensor, set.
        Talk to Greg/maybe Harrison about this, seems to just be a website where a sensor in the building is logging atmospheric pressure, can be used to calibrate our SPT sensors
9.	Order correct valve.
        I believe this in reference to the gas control valves that we flick on/off (either pwm or pulse) to fill the chamber to a precise pressure - check with Greg on the most recent thoughts for this. As of 8/28/2026, the plan is to have 3 valves in parallel (GCV high, GCV low, and HFGV). GCV high and GCV low are both solenoid valves for filling the chamber, while HFGV is a ball valve for high flow air flushes of the chamber/evacuation. The idea is to have a lookup table for GCV high for large pressure jumps, then switch to GCV low (restricted by small orifice or needle valve) and use high-frequency PWM to make the final approach to the target pressure. Have a tested lookup table (e.g. 2 seconds open pulse to GCV high results in 40 Torr pressure increase) and apply some conservative factor (i.e. if gap from target is 80 Torr, then use the pulse that results in a 60 Torr increase) - then, in the final band (i.e. 5 Torr away from target), switch to PID for the GCV low.
10.	Test correct valve.
        Create some test suite/plan for implementation of above.
11.	Change to flow system a la Aachen
        Not sure what this means - ask Greg
12.	Write steps to make program run the old or new experiment
        Write a separate program/interface to run the manual chamber (the one to the right of the automated one) - do NOT clutter the automated program with this.
13.	Write steps to make new program work for new chamber with hot wire ignition.
        Talk to Greg about specifics here - right now, ignition is with 2 electrodes that create a spark between them. In the past, it has been an option to use platinum wire instead (platinum wire effectively blows up). Greg wants the option to run this style of ignition as well.


Notes from me:
- Currently, the automated GUI is bogged down by lots of testing options (filling testing, mixing testing, etc.) - think about what should get removed/what is really essential to the actual running of the experiment once the debugging/testing of the hardware is finished. Maybe have a separate program that axes all of these features.
- Work with Greg to understand his wants/needs for the software - it is admittedly over-complicated now. If you read Pagliaro's dissertaion chapter 2 (/NISTSummer/Datasheets+Papers/PagliaroDissertation.pdf), you can get a good idea on the flow of the experiment. Also, very worth to stare at the plumbing schematic and go ProcedureV3 (/NISTSummer/MyDocumentation/ProcedureV3.docx), tracing what's happening on the schematic. All of this together, and you can understand how to build/optimize the GUI for Greg and others operating it.
- Sorry in advance for the spaghetti Claude code, hopefully you won't have to read it and can just use your own agents.