import os, time
# dismiss
os.system('adb shell input tap 291 2107')
time.sleep(0.5)
# tap info
os.system('adb shell input tap 878 406')
time.sleep(1)
# tap unpair
os.system('adb shell input tap 750 2000') # guess unpair coordinates