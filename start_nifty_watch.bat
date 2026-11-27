@echo off
cd /d e:\nifty
title NIFTY 50 Continuous Live Watch (09:15 - 15:15 IST)
python trader-nifty-options\live_watch.py --interval 300
pause
