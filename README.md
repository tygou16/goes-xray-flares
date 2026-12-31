# GOES X-ray Flux and Solar Flares

An interactive viewer and archive of science-quality GOES soft X-ray data and solar flares since Solar Cycle 24
(December 2008).

## What the page shows

- **Light curves** at 1-8 Å and 0.5-4 Å, one value per minute, for any time range from 10 minutes to one year.
- **Flare list** for the time range in the plot: all flares of C class and above, with start, peak and end time, class,
  NOAA active region (AR) and location.
- **Flare details**: peak flux in both channels, background, rise time, duration, and the original class of flares before
  December 2019.
- **Links** for each flare: SolarSoft Latest Events (class), SolarMonitor (AR number and icon) and Helioviewer (icon).

You can zoom by dragging in the plot, choose dates in a calendar, filter the list by class or AR number, and save the plot
as a PNG. The web address keeps the time range and the filters, so a view can be bookmarked or shared.

## Data

| What | Source |
|---|---|
| X-ray flux | NOAA/NCEI, GOES XRS science-quality L2 1-minute averages: [GOES-8 to 15](https://www.ncei.noaa.gov/products/goes-1-15/space-weather-instruments), [GOES-16 and later](https://www.ncei.noaa.gov/products/goes-r-extreme-ultraviolet-xray-irradiance) |
| Flare times, class and background | NOAA/NCEI [GOES flare report](https://archive.data.noaa.gov/satellite-spaceweather/GOES1-15/docs/goes_science_quality_data/GOES_Flare_Report_ReadMe.pdf) |
| Location and AR number | [NOAA/SWPC event reports](https://www.spaceweather.gov/products/solar-and-geophysical-event-reports) (from the flare report), then SolarSoft Latest Events, then the GOES XRS location |
| SolarSoft links and original classes | SolarSoft Latest Events (LMSAL), through the [Heliophysics Events Knowledgebase](https://www.lmsal.com/hek/) (HEK) |

- **Quality:** minutes that NOAA does not mark as good are left out.
- **Gaps:** gaps of the primary GOES satellite are filled from the secondary satellite, without rescaling. The page draws
  them in a lighter color.
- **Class:** the peak flux at 1-8 Å, including the background. Flares before December 2019 have a higher class here than in
  older lists because of NOAA's updated calibration. Their original class is shown in the flare details.
- **End of a flare:** the time when the flux above the background has dropped to half of its peak.
- **0.5-4 Å peak:** the highest value between the start and the end of the flare.

The data are updated every week.

## Credits

- GOES XRS data and flare report: NOAA National Centers for Environmental Information (NCEI).
- SolarSoft Latest Events and HEK: Lockheed Martin Solar and Astrophysics Laboratory (LMSAL).
- Title image: created by the author from SDO/AIA data. Courtesy of NASA/SDO.
- Linked pages: SolarMonitor and Helioviewer.
- Chart library: [uPlot](https://github.com/leeoniya/uPlot) (MIT license).
- The code of this page is available under the MIT license.

This page is designed for scientific use. It is not an official page of NOAA or NASA, and it is not meant for space weather
forecasts or decisions. The data come without any warranty.
