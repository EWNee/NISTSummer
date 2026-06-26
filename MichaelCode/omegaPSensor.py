import easyocr
from PIL import Image
import numpy
import cv2
import time
import re

reader = easyocr.Reader(['en']) # Sets ocr to parse strings in English

def ocr() :

    cap = cv2.VideoCapture(0) # Capture camera input
    if not cap.isOpened():
        print("Error: Could not open the camera.")
        exit()

    retval = 0.0
    success = False
    prevval = "aaaaaaa"

    while(not success):
        ret, frame = cap.read() # ret is a boolean indicating if the frame was read successfully, frame is the captured image
        success = True
        x, y, w, h = 0, 91, 412, 132  # adjust these to match your display
        frame = frame[y:y+h, x:x+w]

        if not ret:
            print("Can't receive frame. Exiting...")
            return 0.0

        # Convert frame to RGB (EasyOCR uses RGB, OpenCV captures in BGR)
        rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)

        # Use EasyOCR to detect and recognize text
        result = reader.readtext(rgb_frame)

        # Print detected text
        print("Detected text:")
        for (bbox, text, confidence) in result:
            if(text[3:4] != '.') : # Ensures that there is a floating point detected
                text2 = text[0:3] + '.' + text[3:5]
            else :
                text2 = text[0:6]
            if(len(text2) < 6) :
                success = False
                break
            if(ord(text2[5:6]) >= 65 or ord(text2[4:5]) >= 65) : # Ensures that ocr isn't reading a letter instead of a number, otherwise skips to next frame
                success = False
                break
            if(ord(text2[5:6]) <= 47 or ord(text2[4:5]) <= 47) :
                success = False
                break
            # if(ord(text2[0:1]) == 49 and ord(prevval[0:1]) == 55) :
            #     success = False
            #     break
            # if(ord(text2[4:5]) == 56 and ord(prevval[0:1]) == 49) :
            #     success = False
            #     break
            if(confidence < 0.60) :
                success = False
                break
            if((ord(text2[5:6]) == 56 or ord(text2[4:5]) == 56) and confidence < 0.8) :
                success = False
            # if(ord(text2[5:6]) == 56 and confidence < 0.3) :
            #     text2 = text2[0:5] + '0'
            # if(ord(text2[4:5]) == 56 and confidence < 0.3) :
            #     text2 = text2[0:4] + '0' + text2[5:6]
        if(not success) : # continues the loop if camera reads a faulty value
            continue

        retval = float(text2) # Converts the parsed string into a float
        prevval = text2
        cap.release() # Releases the camera

        return retval
