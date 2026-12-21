@echo off
setlocal
cd /d D:\py\zhiyuan-lab-1207
set PYTHONUTF8=1
D:\py\zhiyuan-lab\runtime\python\python.exe -B -c "import sys,runpy; sys.path.insert(0,r'D:\py\zhiyuan-lab-1207'); runpy.run_module('zhiyuan_rag.main',run_name='__main__')" --config D:\py\zhiyuan-lab-1207\training-runs\i1-1000-20261220\project-test.json --data-dir D:\py\zhiyuan-lab-1207\training-runs\i1-1000-20261220\project-data --console
pause
