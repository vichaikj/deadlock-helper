@echo off
rem Creates dist\DeadlockHelper.zip, the version to share: it runs without Python.
rem Needs PyInstaller once: python -m pip install pyinstaller
cd /d "%~dp0"
python src\test_helper.py || goto failed
python -m PyInstaller --noconfirm --clean --windowed --name DeadlockHelper --specpath build --icon "%~dp0src\icon.ico" --add-data "%~dp0src\icon.ico;." --add-data "%~dp0src\purchase_mod.js;." src\helper.py || goto failed
cd dist
python -m zipfile -c DeadlockHelper.zip DeadlockHelper || goto failed
echo Created: dist\DeadlockHelper.zip
pause
exit /b 0
:failed
echo The zip was not created.
pause
exit /b 1
