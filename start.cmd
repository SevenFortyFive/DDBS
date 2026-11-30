@echo off
setlocal EnableExtensions
chcp 65001 >nul
pushd "%~dp0"
if errorlevel 1 goto :failed
set "PYTHONUTF8=1"

set "DB_CONDA_PYTHON="
if defined CONDA_PYTHON_EXE if exist "%CONDA_PYTHON_EXE%" set "DB_CONDA_PYTHON=%CONDA_PYTHON_EXE%"
if not defined DB_CONDA_PYTHON if exist "%USERPROFILE%\miniconda3\conda-meta\history" set "DB_CONDA_PYTHON=%USERPROFILE%\miniconda3\python.exe"
if not defined DB_CONDA_PYTHON if exist "%USERPROFILE%\miniforge3\conda-meta\history" set "DB_CONDA_PYTHON=%USERPROFILE%\miniforge3\python.exe"
if not defined DB_CONDA_PYTHON if exist "%USERPROFILE%\anaconda3\conda-meta\history" set "DB_CONDA_PYTHON=%USERPROFILE%\anaconda3\python.exe"
if defined DB_CONDA_PYTHON goto :find_env

set "DB_CONDA="
if defined CONDA_EXE if exist "%CONDA_EXE%" set "DB_CONDA=%CONDA_EXE%"
if not defined DB_CONDA for %%F in (conda.bat conda.exe) do if not "%%~$PATH:F"=="" set "DB_CONDA=%%~$PATH:F"
if not defined DB_CONDA if exist "%USERPROFILE%\miniconda3\condabin\conda.bat" set "DB_CONDA=%USERPROFILE%\miniconda3\condabin\conda.bat"
if not defined DB_CONDA if exist "%USERPROFILE%\miniforge3\condabin\conda.bat" set "DB_CONDA=%USERPROFILE%\miniforge3\condabin\conda.bat"
if not defined DB_CONDA if exist "%USERPROFILE%\anaconda3\condabin\conda.bat" set "DB_CONDA=%USERPROFILE%\anaconda3\condabin\conda.bat"
if not defined DB_CONDA (
  echo Conda was not found. Open this script from a Conda Prompt or install Miniconda.
  goto :failed
)

:find_env
call :locate_env
if not errorlevel 1 goto :run
echo Creating the database-hw environment...
call :conda create --yes --name database-hw --override-channels --channel conda-forge python=3.11 pip
if errorlevel 1 goto :failed
call :locate_env
if errorlevel 1 goto :failed

:run
set "PATH=%DB_PREFIX%;%DB_PREFIX%\Library\mingw-w64\bin;%DB_PREFIX%\Library\usr\bin;%DB_PREFIX%\Library\bin;%DB_PREFIX%\Scripts;%PATH%"
"%DB_PREFIX%\python.exe" -c "import numpy, PIL"
if errorlevel 1 (
  echo Installing project dependencies from requirements.txt...
  "%DB_PREFIX%\python.exe" -m pip install -r requirements.txt
  if errorlevel 1 goto :failed
  "%DB_PREFIX%\python.exe" -c "import numpy, PIL"
  if errorlevel 1 goto :failed
)
call :prepare_requested %*
if errorlevel 1 goto :failed
"%DB_PREFIX%\python.exe" -u run.py launch --open %*
if errorlevel 1 goto :failed
popd
exit /b 0

:failed
echo Startup failed. Review the error above.
pause
popd
exit /b 1

:prepare_requested
if "%~1"=="" exit /b 0
if /I "%~1"=="--resnet" goto :prepare_torch
shift
goto :prepare_requested

:prepare_torch
"%DB_PREFIX%\python.exe" -c "import torch, torchvision" >nul 2>&1
if not errorlevel 1 exit /b 0
echo Installing PyTorch CPU and TorchVision into database-hw...
"%DB_PREFIX%\python.exe" -m pip install --no-user -r requirements-resnet.txt
exit /b %errorlevel%

:locate_env
set "DB_PREFIX="
set "DB_LOOKUP=%TEMP%\database-hw-%RANDOM%-%RANDOM%.txt"
call :conda list --name database-hw >"%DB_LOOKUP%" 2>&1
for /f "usebackq tokens=1-5,*" %%A in ("%DB_LOOKUP%") do if "%%A %%B %%C %%D %%E"=="# packages in environment at" set "DB_PREFIX=%%F"
del "%DB_LOOKUP%" >nul 2>&1
if not defined DB_PREFIX exit /b 1
set "DB_PREFIX=%DB_PREFIX:~0,-1%"
exit /b 0

:conda
if defined DB_CONDA_PYTHON goto :conda_python
call "%DB_CONDA%" %*
exit /b %errorlevel%

:conda_python
"%DB_CONDA_PYTHON%" -m conda %*
exit /b %errorlevel%
