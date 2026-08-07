This is Michael's ReadME file for the code in the NISTSummer folder
Anything that is not commented on in this is something that I was not the primary creator of and I cannot speak to its reliability or usefulness
If you have any other questions regarding the info here, you can reach out to me at email below

Email: mikedonnelly315@gmail.com

All of my code is in the 2LManualProgram folder.

Modbus:

 - modbus.py:
    - This code is fully commented by me
    - When the program is run, it gives directions how to use
    - This has been replaced by the gui with regards to how the modbus is controlled
       - If someone needs general knowledge on how to control a waveshare modbus module, this is a useful resource

Pressure Sensors:

 - baritron.py
    - This is the base code for just reading the Baratron
    - Running the code just reads the Baratron once
    - This has been moved into a class with the other pressure sensors that can be called by the main program

 - baritronMensorClasses.py
    - This is the program that combined all of the gages into classes that can be called by other programs
    - I am not sure if this is what is currently called by the main program, but you would need to ask Ben to get a definite answer
    - If you are looking to combine things into classes that can be called, this is a great program to look at for general structure

 - mensornew.py
    - This is the code for just reading the Mensor
    - Running the code reads the Mensor once
    - This has been moved into a class with the other pressure sensors that can be called by the main program

 - runGages.py
    - This program was the first program that called the classes
    - This proved that we could easily call classes and shows basic steps to call classes

DAQ: These will be covered in order from left to right (Module 1-5)

   Voltage Input:
    - analogInput.py
       - Running this program reads the input of the 1 and 20 channels on the analog input DAQ module
       - Wires get plugged into the giant green box thing attached to the module

   ***I don't know which dynamic pressure code is the correct one
      The correct one should be connected to the main program
      They might both work and the one is a class, but I don't want to give false information
      Whatever is in the main code works (I think, it's kind of hard to judge)

   Current Output:
    - AnalogOutput.py
       - This allows the user to input a current between 4 and 20 mA and then the DAQ will start outputting that voltage

   Temperature Module:
    - temp.py
       - This reads the temperature that the RTD is reading by just running the program

   Relay Module:
    - digitalOutput.py
       - This is not a digital output module, just a relay module
       - Running just activates the relay
   Voltage Output:
    - voltageOut.py
       - This outputs whatever target kV is typed into that line of the code
       - Ben has this implemented into the main code by just inputting a value into the GUI
       - If you want to control what voltage is output, separately from the high voltage power supply:
          - Get rid of the line that says target_kV = 
          - Get rid of target_kV * (5.1 / 15)
          - Replace that side of the equal sign with whatever value you want to be the voltage output
