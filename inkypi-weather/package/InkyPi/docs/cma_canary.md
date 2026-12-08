# Zero 2 W 64 MiB CMA tryboot canary

`dtoverlay=vc4-kms-v3d` reserves 256 MiB of contiguous memory (CMA) on a
Raspberry Pi Zero 2 W, which has 448 MiB in all; the overlay's own help says
that size needs a 1 GiB board. Measured on the frame on 2026-12-08, 53-98 MiB of
that reservation stayed free through a whole Weather render while the memory
outside it sat at the kernel's low watermark, the main process was swapped out
and the compressed swap filled to 84-89 %. `MemAvailable` counts the free CMA
pages, so every threshold the application derives from it read too high.

This capability tries `dtoverlay=vc4-kms-v3d,cma-64` for one boot and, only on
that boot and only after the kernel reports the 64 MiB reservation, can write
the same one-line change to `config.txt`.

## Fixed operator commands

```sh
sudo /usr/local/sbin/inkypi-update --cma-canary status
sudo /usr/local/sbin/inkypi-update --cma-canary start
sudo /usr/local/sbin/inkypi-update --cma-canary commit
sudo /usr/local/sbin/inkypi-update --cma-canary rollback
```

`start` writes a release-, updater- and config-bound `tryboot.txt`: the normal
`config.txt` with its one plain `dtoverlay=vc4-kms-v3d` line given `,cma-64`,
then invokes exactly `reboot '0 tryboot'`. A config that has no such line, has
it twice, has it inside a conditional section, already sets a CMA size or uses
`include` is refused before anything is written.

Tryboot is one-shot, so a crash or reset on the trial boot loads the original
`config.txt` again; `status` then reports `auto_rolled_back` and `rollback`
clears the record.

`commit` is accepted while `status` is `testing` and `/proc/meminfo` shows
`CmaTotal: 65536 kB`. It replaces `config.txt` with the trial's content, removes
the owned `tryboot.txt` and the state record, and needs no further reboot. An
interrupted commit reports `commit_in_progress`; run `commit` again.

`rollback` works as in the GPU-memory canary (`gpu_memory_canary.md`): it
removes the owned `tryboot.txt`, reboots normally and is run once more after
the host returns to finalize.

Either canary's state blocks a normal release update and the other canary.
To undo a committed change, edit that one line of `config.txt` back and reboot.
