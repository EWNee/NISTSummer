# 6/25/26 Benjamin A. Smith
# displays usb camera feed in a window, press 'q' to quit
# generated with CLaude
# findings: to caputre 5.5" OMEGA readout, back of PCB must be 9.75" away

import cv2

cap = cv2.VideoCapture(1)

if not cap.isOpened():
    cap = cv2.VideoCapture(0)

if not cap.isOpened():
    print("Error: Could not open camera.")
    exit(1)

print("Press 'q' to quit.")

while True:
    ret, frame = cap.read()
    if not ret:
        print("Error: Failed to grab frame.")
        break

    cv2.imshow("FOVTest", frame)

    if cv2.waitKey(1) & 0xFF == ord('q'):
        break

cap.release()
cv2.destroyAllWindows()
