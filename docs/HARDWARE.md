<img src="../assets/logo.svg" width="64" alt="Wildlife Network">

# Build a Wildlife Network Base

This guide takes you from a box of parts to a Base that is listening, identifying birds and showing up on the [Wildlife Network](https://wlnw.org) map. No soldering and no programming are needed. Plan on about an hour for an indoor Base and half a day for an outdoor, solar-powered one.

There are three ways to build one. Pick the row that matches where the Base will live, then follow the steps.

| Build | Where | Power | Internet |
|---|---|---|---|
| **A. Indoor or sheltered** | A window sill, balcony, verandah, garden shed | Wall socket | Your Wi-Fi |
| **B. Outdoor with mains power** | A garden, campus, farm building | Wall socket through an outdoor cable | Your Wi-Fi, or a 4G SIM |
| **C. Remote, off grid** | A reserve, forest edge, field station | Solar panel and battery | 4G SIM, or a phone collects the data on visits |

## 1. Parts

### Every build

| Part | What to look for | Approx. cost |
|---|---|---|
| Raspberry Pi 4 Model B (2 GB or more) or Raspberry Pi 5 | Buy from an official reseller. The Pi 4 uses less power, which matters for solar. | ₹4,500 to 7,500 (US$50 to 80) |
| microSD card, 32 GB or larger | A known brand, "A1" or "A2" rated. Cheap cards fail after months of constant writing. | ₹400 to 800 (US$4 to 9) |
| USB microphone | See [Choosing a microphone](#choosing-a-microphone). | ₹1,000 to 4,000 (US$11 to 45) |
| Power supply | Pi 4: official 5.1 V 3 A USB-C. Pi 5: official 5.1 V 5 A (27 W) USB-C. Phone chargers often cause random restarts. | ₹700 to 1,200 (US$8 to 13) |
| Case or heatsink for the Pi | A case with a fan, or a large aluminium heatsink case. It keeps the Pi cool in summer. | ₹500 to 1,200 (US$5 to 13) |
| Computer with an SD card reader | To flash the card once. Any Windows, macOS or Linux computer. | (you have it) |

### Add for outdoor builds (B and C)

| Part | What to look for | Approx. cost |
|---|---|---|
| Weatherproof enclosure | IP65 or better ABS junction box, light coloured, about 200 × 150 × 100 mm or larger. | ₹600 to 1,500 (US$6 to 16) |
| Cable glands | PG7 or PG9 nylon glands, one per cable that goes through the box. | ₹100 to 300 (US$1 to 3) |
| Breather vent | A small vent plug (often sold as "Gore vent" or "IP68 breather"). Stops condensation building up inside. | ₹150 to 400 (US$2 to 4) |
| Silica gel packs | A few sachets inside the box, replaced at each visit. | ₹50 (US$1) |
| Microphone shield | A short length of PVC pipe or a small plastic cup to keep rain off the microphone, and a foam windscreen. | ₹100 to 300 (US$1 to 3) |
| Mounting | Pole clamps, a bracket or stainless steel cable ties. | ₹200 to 600 (US$2 to 6) |

### Add for 4G (B or C without Wi-Fi)

| Part | What to look for | Approx. cost |
|---|---|---|
| USB 4G modem | Easiest: a "HiLink" USB dongle (for example Huawei E3372h); it appears to the Pi as a network cable and needs no setup on the Base. Alternative: a Quectel EC25 USB modem, which the Base sets up with your SIM's APN. | ₹2,000 to 4,000 (US$20 to 45) |
| Data SIM | Any operator with coverage at the site. A Base sends only a few kilobytes a day, so the smallest data plan is enough. | Plan dependent |

### Add for solar (C)

A Pi 4 running BirdNET-Go draws about 3 to 5 W around the clock, which is roughly 100 Wh a day. Size the system for the cloudiest week of the year, not for a sunny day.

| Part | What to look for | Approx. cost |
|---|---|---|
| Solar panel | 50 W, 12 V, monocrystalline. 30 W can work in sunny months but often runs out during the monsoon. | ₹2,000 to 3,500 (US$20 to 40) |
| Battery | 12 V LiFePO4, 20 Ah (about 256 Wh, two to three days without sun). Avoid ordinary lead acid in hot places. | ₹5,000 to 8,000 (US$55 to 85) |
| Solar charge controller | 10 A, with a LiFePO4 setting. MPPT is better than PWM but costs more. | ₹800 to 3,000 (US$9 to 30) |
| 12 V to 5 V converter | A step-down (buck) converter with a USB-C output: 5 V 3 A for a Pi 4, 5 V 5 A for a Pi 5. | ₹400 to 900 (US$4 to 10) |
| Fuse and holder | An inline 5 A fuse on the battery's positive wire. | ₹100 (US$1) |
| Wire | 1.5 mm² (or 16 AWG) red and black, with ring terminals for the battery. | ₹200 (US$2) |

Prices are rough estimates from Indian retail listings in 2026, not quotes; US dollar figures are converted at ₹93 to US$1 (24 December 2026) and rounded, and prices outside India will differ. A complete solar Base costs roughly ₹15,000 to ₹25,000 (US$160 to 270) depending on the parts you choose.

### Choosing a microphone

The microphone matters more than any other part: a good one hears birds two or three times farther away.

- **Good:** an omnidirectional USB microphone, or a USB sound card with an external microphone. Microphones built on the Primo EM272 capsule are widely used by BirdNET-Pi and BirdNET-Go stations.
- **Usable for a start:** a USB lavalier (clip-on) microphone.
- **Avoid:** webcams, headsets, and microphones with automatic noise cancelling: they filter out bird song.
- Use one microphone per Base. The Base sets BirdNET-Go to the first USB microphone it finds (the Pi's own audio socket cannot record). If several are connected, unplug the ones you do not want, or choose one yourself (below).

#### How the microphone is chosen, and how to change it

At install time and every time BirdNET-Go starts, the Base looks for sound devices that can record (`arecord -l`) and writes the first USB one into BirdNET-Go's settings, for example `":1,0"` (card 1, device 0). It only does this while BirdNET-Go is still on its default (`sysdefault`) or on a microphone the Base chose itself, so a choice you make is kept. If no microphone is plugged in, the dashboard shows **No microphone found**.

To use a different microphone: open BirdNET-Go's page at http://10.42.0.1:8080, open its audio settings, pick the device and save. Or, over SSH, run `python3 /opt/wnbase/mic.py --list` to see the devices, set `device:` under `realtime: audio: sources:` in `~/birdnet-go-app/config/config.yaml`, and run `sudo systemctl restart birdnet-go`. To let the Base choose again, set it back to `sysdefault`.

## 2. Flash the SD card

1. On your computer, install [Raspberry Pi Imager](https://www.raspberrypi.com/software/).
2. Download the newest `wildnetwork-base` `.img.xz` file from [Releases](https://github.com/arunrajiah/wildnetwork-base/releases), with the `.img.xz.sha256` file beside it, and check it as described in the [README](../README.md#flash-an-sd-card) (it must say `OK`).
3. Put the microSD card in your computer. In Imager, choose your Raspberry Pi model, then **Operating System > Use custom**, pick the downloaded file, pick the card, and write it. Skip Imager's "OS customisation" step: the Wildlife Network image does not use it.
4. Optional: to log in over SSH later, open the card's `bootfs` drive and add a file named `wildnetwork-ssh.pub` containing your SSH public key.

**Other option: start from Raspberry Pi OS.** Flash Raspberry Pi OS Lite (64-bit) with Imager instead and add the Base software, either with one command over SSH or with no keyboard at all (a line added to the card's `user-data` file). See [One command, or no keyboard at all](../README.md#one-command-or-no-keyboard-at-all). The result is the same Base; the setup details are then in `wildnetwork-setup.txt` on the card's `bootfs` drive.

## 3. Test it on a table first

Always test indoors before you climb a pole.

1. Put the card in the Pi. Plug in the microphone (and the 4G modem with its SIM, if you use one).
2. Connect the power supply. The red light comes on, and the green light flickers while it starts.
3. Wait about 2 minutes. The first start takes longer than later ones.
4. On your phone, open the Wi-Fi settings and join **Wildlife Network-XXXX**. The password is printed on the label as `wn-` followed by the setup code. No label yet? The setup code is also in the file `wildnetwork-setup.txt` on the card's `bootfs` drive, and on the screen if you plug in a monitor.
5. Open **http://10.42.0.1** in the phone's browser. You should see the Wildlife Network Base dashboard.
6. Play a bird recording from another phone or speaker near the microphone. Within a minute or two it should appear under recent detections. BirdNET-Go's own page at http://10.42.0.1:8080 shows the live sound level, which tells you the microphone is working. Its settings need a password: in the dashboard's Setup, enter the setup code and tap **Show BirdNET-Go password**.

**Power-cut check** (do it once per Base, with the Base on your home Wi-Fi, before it goes outdoors):

1. Note the time, then pull the power plug. Wait 10 seconds and plug it back in.
2. Within about 2 minutes the dashboard must open at `http://<hostname>.local` on your home Wi-Fi, and the hotspot `Wildlife Network-XXXX` must not be in your phone's Wi-Fi list.
3. Repeat 5 times in a row. It must rejoin home Wi-Fi every time.
4. Over SSH, `journalctl -t wn-net --since today` shows one line per start ("home Wi-Fi connected at boot ..."). If any start says "switch to hotspot", note the reason in that line and report it.

If nothing appears, see [Troubleshooting](#7-troubleshooting).

## 4. Set it up

Do this while the Base is still on the table.

**With the Wildlife Network field app** (BirdEcho): choose "Wildlife Network Base" and follow the steps.

**With any browser:** on the dashboard, open **Setup** and enter:

1. The **setup code** from the label.
2. A **name** for the station, for example "Hill top school". It is shown publicly, so do not use a person's name or a home address.
3. The **location**. Use the phone's location or type the coordinates. The exact position stays on the Base so BirdNET-Go can rule out birds that do not occur there; Wildlife Network only receives it rounded to about 1 km.
4. **How it reaches the internet:** your Wi-Fi network and password, or your SIM's APN for a 4G modem (common APNs in India: Jio `jionet`, Airtel `airtelgprs.com`, Vi `www`; check with your operator). HiLink dongles need no APN here. Leave it empty if a phone will collect the data on visits.

Saving the location also sets the Base's **time zone** from it (no internet needed), so BirdNET-Go, the BirdEcho Feed and Studio show local times. The dashboard footer shows the zone, for example "Time zone Asia/Kolkata (from the location)". To use another zone, type it under **Advanced** in Setup.

Once it has internet, the Base registers itself with Wildlife Network and starts sending. Within about 15 minutes it appears under **Device health** on the [stations page](https://wlnw.org/stations).

**Testing first?** Tick **Test station** in Setup while the Base is on your table. Its detections then stay off the public map (the dashboard says "Test station, not on the public map"). Untick it when the Base is in its real place.

## 5. Build the outdoor enclosure

Skip this for an indoor Base.

```
                 ┌──────────────── enclosure (lid up) ─────────────────┐
                 │                                                      │
  solar panel ───┼─▶ charge controller ──▶ battery (fused + wire)      │
                 │          │                                           │
                 │          └──▶ 12 V to 5 V converter ──▶ Raspberry Pi │
                 │                                          │    │      │
                 │                               4G modem ──┘    │      │
                 │                                                │      │
                 └──────────── cable gland ───────────────────────┼──────┘
                                                                  │ USB cable
                                                      microphone, pointing down,
                                                      under a rain shield
```

1. **Plan the layout.** Lay the parts inside the open box: the Pi at the top (heat rises away from the battery), the battery at the bottom, and the controller and converter in between. Keep 2 to 3 cm of air around the Pi.
2. **Drill the holes in the bottom** of the box, never the top: one for each cable gland (solar cable, microphone cable) and one for the breather vent. Holes on the bottom keep rain out.
3. **Fit the glands and the vent**, and tighten them by hand plus a quarter turn.
4. **Mount the parts** with double-sided mounting tape or small screws into the box's mounting plate.
5. **Wire the power** (solar build). Connect in this order, so the controller recognises the battery voltage:
   1. battery to the charge controller (with the fuse on the positive wire);
   2. solar panel to the controller;
   3. the 12 V to 5 V converter to the controller's load output (or directly to the battery, through the fuse);
   4. the converter's USB-C to the Pi.
   
   Red is positive, black is negative. Check twice before connecting the battery.
6. **Run the microphone cable** through its gland and fit the microphone outside, pointing down, under the rain shield, with the foam windscreen on. Leave a small drip loop in the cable below the gland so water runs off instead of into the box.
7. **Add the silica gel packs** and close the lid.

## 6. Install it outdoors

1. **Height:** 2 to 4 metres up, on a pole, a tree (with a strap, not nails) or a wall bracket.
2. **Away from noise:** at least 20 metres from roads, generators, water pumps and air conditioners if you can. Noise hides bird song.
3. **Shade the box, sun the panel:** the Pi slows down above about 80 °C. Put the box on the shaded side of the pole or under a small roof, and point the panel south (in India and the northern hemisphere), tilted at about your latitude.
4. **Microphone in the open:** not pressed against a wall or inside foliage. Sound should reach it from all sides.
5. **Check the 4G signal** at the exact spot with a phone on the same operator before you fix the box.
6. **After 24 hours,** look at the Base on the [stations page](https://wlnw.org/stations): its last report time, battery and storage. Detections from it appear on the map.

**On each visit** (every one to three months): wipe the panel, replace the silica gel, check the cable glands and the microphone windscreen, and look for ants or wasps in the box. If the Base has no 4G, open the field app near it so the phone collects the waiting detections.

## 7. Troubleshooting

| What you see | Likely cause | What to do |
|---|---|---|
| No Wildlife Network-XXXX Wi-Fi after 3 minutes | The card was not written correctly, or the Base joined a known Wi-Fi network | Flash the card again. If it joined your Wi-Fi, open http://wildnetwork-base-XXXX.local on that network instead. |
| The Pi restarts on its own | Power supply too weak, or the battery is low | Use the official supply. On solar, check the battery voltage and the converter rating. |
| No detections after playing bird sounds, or **No microphone found** on the dashboard | Microphone not found, the wrong one chosen, or too quiet | Plug the microphone in and restart the Base (the Base picks it up when BirdNET-Go starts). Open http://10.42.0.1:8080 and check the sound level. Try another USB port; unplug other sound devices. See [How the microphone is chosen](#how-the-microphone-is-chosen-and-how-to-change-it). |
| Many wrong species | The location is not set, or the microphone picks up a lot of noise | Set the location in Setup. Move the Base away from noise. |
| Installed on Raspberry Pi OS, but no hotspot, no dashboard or no BirdNET-Go | The install stopped early | Read `/var/log/wnbase-install.log` (over SSH, no sudo needed). It ends with the reason and the command to run again. |
| Label lost | | Put the SD card in a computer and open `wildnetwork-setup.txt` on its `bootfs` drive. |
| After a power cut the Base stays on its own hotspot and stops uploading | Home Wi-Fi was slow to come back | Nothing to do: the Base waits up to 90 seconds for home Wi-Fi at boot and tries it again every 5 minutes while no phone is on the hotspot. `journalctl -t wn-net` shows each switch and why. Logs are kept across power cuts: `journalctl -b -1 -t wn-net -u wdx-agent` shows the boot before. |
| The Wi-Fi router or its password changed | The Base cannot join its home Wi-Fi | Join the Base's hotspot and enter the new network in Setup, or put the card in a computer and add `wildnetwork-wifi.txt` to `bootfs` (see [Set home Wi-Fi from the SD card](../README.md#set-home-wi-fi-from-the-sd-card)). |
| Detection times in BirdNET-Go or the BirdEcho Feed are hours off | The Base is on the wrong time zone (UTC before setup) | Check the zone in the dashboard footer. Set the location in Setup, or type the zone under **Advanced** (for example `Asia/Kolkata`), or put `wildnetwork-timezone.txt` with `timezone=Asia/Kolkata` on `bootfs` (see [Set the time zone from the SD card](../README.md#set-the-time-zone-from-the-sd-card)). Times sent to Wildlife Network are right either way. |
| Detections stay on the Base | No internet | Check the APN or Wi-Fi in Setup, the SIM's data balance, or the signal. A phone with the field app can collect the data meanwhile. |
| "Will connect to Wildlife Network when the Base has internet" never changes | Internet is not reaching the Base | Same as above; the Base retries on its own. |
| Hot Base, slow detections in summer | Overheating | Add shade, a fan case or a bigger heatsink; move the box out of direct sun. |
| Lost the setup code | | It is in `wildnetwork-setup.txt` on the card's `bootfs` drive. |

Still stuck? Open an issue on [GitHub](https://github.com/arunrajiah/wildnetwork-base/issues) or write to arunrajiah@gmail.com with a photo of your build and what the dashboard shows.

## Safety

- Use a fuse on the battery's positive wire. A short circuit from a lithium battery can start a fire.
- Do not work on mains wiring yourself: use a ready-made weatherproof outdoor extension or ask an electrician.
- Get permission before installing on land you do not own, and from the forest department before installing inside a protected area.
