# SyCo Test Suite — LCOS live hardware bench

An unofficial x86-64 live remix of [LCOS 1.0.2](https://github.com/BryanLunduke/LCOS/releases/tag/1.0.2). Retains its Xfce desktop, SysV init, XLibre and Debian-signed Linux 7.3.4 kernel. The browser, games, office suite and Calamares installer are removed. The image contains a snapshot of the ClamAV main, daily and bytecode databases.

## Boot a PC

1. Run `sha256sum -c SyCo-Test-Suite-USB.img.sha256` here. Write `SyCo-Test-Suite-USB.img` as a disk image to a spare USB drive (4 GB or larger) with an image writer. This erases that USB. In Rufus select DD mode.
2. Use the PC's one-time boot menu to select the USB. Use legacy BIOS or 64-bit UEFI. Secure Boot can stay enabled on systems trusting the Microsoft third-party UEFI CA. The opening report shows the current Secure Boot state. The live account is `lcos`, password `live`. Allow 4 GB RAM or more for scanning.
3. Choose SyCo Test Suite Live. Reopen SyCo Test Suite from the panel or System menu. No network is required for the bundled tests or definitions. Changes live in RAM. Save reports on another writable drive before rebooting.

## Test workflow

- Start with **System report**, **Drives & partitions** and **SMART health**. GSmartControl can launch drive self-tests. Use Disks for volume information; formatting and partition actions there change data.
- Open **Temperatures** before the 60-second all-core CPU load or glmark2. Stop if cooling is inadequate. The desktop RAM check only covers 256 MiB. For full memory testing on legacy BIOS or non-Secure Boot systems choose **Memtest86+** from the boot menu and let it complete at least one pass.
- Check graphics information before benchmarking: llvmpipe means software rendering. Test audio with the stereo sample. For bandwidth, run `iperf3 -s` on a second computer and `iperf3 -c SERVER_IP` in Terminal. Other utilities include `nvme`, `ethtool`, `evtest`, `lshw`, `sensors`, `dmidecode`, `hwinfo`, `htop` and `iw`.
- **ClamAV scanner**: connect to the Internet and update signatures if possible. Mount the target read-only before opening it in the file manager. Select **Scan folder** and choose its mount directory (typically `/media/lcos/LABEL`). Scan each filesystem separately. Encrypted disks must first be unlocked. A read-only mount is not a forensic write blocker. Results report detections and size-limit alerts without deleting files. Review errors and skipped files in the summary. Updates are per boot; rebuild periodically to refresh the engine and offline definitions.

## Recovery

Use **Recovery** before running filesystem repairs, antivirus scans or surface tests on a failing drive. For irreplaceable data on a disk that clicks or repeatedly disappears, stop and consider professional recovery first.

### Find and back up selected files

For a drive with serious read errors, prefer imaging first. Searching a live filesystem reads its directory tree and may stress a failing disk.

1. Open **Recovery → Find & back up files**. In **Files**, mount the healthy backup drive. Leave the source unmounted. Click **Refresh** and select the source partition. Supported filesystems: NTFS, exFAT, FAT, ext2/3/4 and XFS. Active disks, encrypted containers and the live boot disk are excluded.
2. For example, enter `PDF invoices from 2025` and click **Ask OpenCode**. This uses the configured live-session CLI and provider. Only your description is supplied to OpenCode, before mounting. Review its proposed filename patterns and click **Search**. For offline use, type a name fragment or semicolon-separated patterns such as `*invoice*2025*.pdf;*2025*invoice*.pdf` directly. Search matches filenames, not file contents.
3. The suite mounts the volume read-only in a private mount namespace. It skips links and lists up to 1,000 matching files. Check the files you want and choose **Back up selected**. Select a folder on a different physical disk. Copies go into a new `SyCo-backup-*` folder, preserving the directory structure. Each copy is flushed and read back for SHA-256 verification.
4. The temporary session ends when the backup finishes, the search returns no matches, or you click **Stop / unmount**. Wait for completion, then eject the backup drive in Files. A failed copy stops the job; previously verified files remain.

### Image a disk and recover from the image

1. Leave the source disk and its partitions unmounted. Use **Files** to mount a separate healthy drive. Allow at least the full source capacity plus some extra space; a nominally identical size drive may be too small after formatting. Use ext4, exFAT or NTFS, not FAT32 for images over 4 GiB.
2. **Create image** lists unmounted whole disks. Check the model, capacity and serial, then choose a destination folder. GNU ddrescue makes a first pass without scraping. It writes `disk.img`, `disk.map` and `source.json` in a new `SyCo-rescue-*` folder. Preserve the entire folder. Stop with **Stop** and wait for the job to finish before disconnecting any drive.
3. **Map status** reads a map without accessing the source. **Resume image** continues a first pass from the existing folder, checking the disk identifier and size. Resume requires a serial or WWN; check USB adapters report a unique identifier. **Retry bad areas once** allows scraping and one retry pass. It can stress a failing drive. Prefer recovering from the first image when possible.
4. When imaging has stopped, disconnect the failing disk. Select **TestDisk** for partitions and files, or **PhotoRec** for file carving when the filesystem is damaged. Choose a raw image, then a writable folder with enough space for the recovered files. The terminal sees the image read-only as `/tmp/disk.img` and a new output directory as `/mnt`. In TestDisk use List and Copy, choosing `/mnt` as the destination. PhotoRec defaults to `/mnt/recovered*`; carved files may lack original names and folders. Quit the terminal tool before resuming imaging. Verify recovered files independently: even a successful copy does not prove the filesystem is intact.

### Surface scan

**Surface scan (badblocks)…** performs a read-only `badblocks` pass over an unmounted whole disk in a restricted sandbox, reporting unreadable sectors. It never writes to the disk and cannot remap bad sectors or refresh weak magnetic data, so it is not a drop-in replacement for SpinRite's repair modes. A full scan can take hours and stresses the media; image the disk first when the data is important. For drive firmware self-tests use **GSmartControl**, and for repeated retries on unreadable areas use **Retry bad areas once…** (GNU ddrescue).

### Visual map and bad-sector file report

Several open-source tools complement the recovery workflow: TestDisk and PhotoRec cover Disk Drill–style partition and file recovery, GNU ddrescue handles careful imaging and retries, and `ddrutility` provides the closest open-source equivalent to SpinRite's bad-sector investigation (its `ddru_diskutility` READ LONG commands are obsolete on most modern drives, so it is not a true SpinRite replacement).

- **Map viewer…** opens `ddrescueview` on a `disk.map` file for a graphical view of recovered, untried and bad areas.
- **Files in bad sectors…** uses `ddrutility` (`ddru_ntfsfindbad` for NTFS, `ddru_findbad` for ext/FAT/HFS+) to match the errors in `disk.map` against a *recovered copy or image*, then writes `NTFSFINDBAD.LOG` or `results_summary` to the chosen folder. Never run it against the failing source disk; results are only meaningful when the map's destination matches the selected image and NTFS partition offset is detected correctly.

## Rebuild

On Linux x86-64 with Docker, curl and about 15 GB free, run `./build` here. The script verifies the upstream ISO SHA-256, replaces the generated `work/root` and `work/iso` trees, installs `packages` from signed Devuan repositories and reconstructs the hybrid boot image. Docker uses the host user namespace for root ownership and device nodes. The resulting USB image, ISO, manifest and checksums appear here. The script retains the verified original ISO under `work/` for future rebuilds and removes the extracted files after success. To clean up an interrupted build use `./run rm -rf work/root work/iso`.

## Verification

`./vm secure`, `./vm bios` or `./vm uefi` starts a headless, offline KVM test with no host disk attached. In a second terminal use `./screen bios` (Python + Pillow) to capture `work/bios.png`, `./screen bios 'sendkey ret'` to select a menu entry, or `./screen bios quit` to shut the VM down. Substitute `secure` for Microsoft-key OVMF Secure Boot with USB emulation or `uefi` for plain UEFI. Each build checks the scanner against a clean file and the EICAR antivirus test string in a temporary RAM directory.

See `manifest.tsv` for package versions. ClamAV 1.4.6 is the Devuan stable package in the initial build; FreshClam may recommend a newer upstream engine. Signature updates do not replace the engine. The package manifest is also on the ISO at `/live/filesystem.packages`.

[Diagnostics screenshot](diagnostics.png) · [Scanner screenshot](scanner.png) · [Recovery screenshot](recovery.png) · [BIOS menu](boot-menu.png) · [UEFI menu](uefi-menu.png)

## USB boot compatibility

The live-only USB image uses a single active FAT32 EFI partition, Microsoft-signed shim at `EFI/BOOT/BOOTX64.EFI`, and SYSLINUX for legacy BIOS. The partition is 2.5 GiB; the remaining space on larger sticks is unallocated. Use `IMAGE=SyCo-Test-Suite-USB.img ./vm secure` or `IMAGE=SyCo-Test-Suite-USB.img ./vm usb-bios` for USB emulation. The separate ISO remains available for optical media and virtual machines.

If the USB is absent from the firmware menu, plug it directly into the PC before powering on. Try a different port, check USB boot is enabled and turn off firmware Fast Boot. If available, choose Boot from EFI File and select `EFI/BOOT/BOOTX64.EFI` on `SYCO_TEST`.
