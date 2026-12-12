@echo off
rem Run ONCE as Administrator: lets the phone reach the scanner on the office Wi-Fi.
netsh advfirewall firewall add rule name="Axtron Scanner Phone" dir=in action=allow protocol=TCP localport=47615 profile=private,domain
echo Done. If your Wi-Fi is set to "Public" network in Windows, change it to "Private".
pause
