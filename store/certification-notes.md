# Text for Partner Center

## Submission options > Notes for certification

No account or setup is needed. To test: start the app, press "Add files…", choose any picture, video, document or PDF, then press "Convert". Results go to Documents\Converted ("Open output folder").

Microsoft Office is optional. The app works without it. When Word, PowerPoint or Excel is installed, it is automated locally to convert Office documents. Without Office, .doc, .ppt and .odp files are refused with a message that explains why.

The app uses Microsoft Edge (headless, offline) to print web pages to PDF, and includes the open source programs FFmpeg (ffmpeg.exe, ffprobe.exe) and Pandoc (pandoc.exe). It installs no drivers or services, downloads no code and does not start with Windows. UniversalConverter.exe is the signed Python runtime, which runs the Python code in the package.

## Submission options > Restricted capabilities > runFullTrust: why is it needed?

This is a desktop (Win32) app written in Python with a Tk window, packaged as MSIX. It needs full trust to run its included converters (FFmpeg and Pandoc), to automate the user's installed Microsoft Word, PowerPoint and Excel through COM, and to read the files and write to the output folder the user selects. It does not change system settings and does not ask for administrator rights.
