# traccar-trips

Shows all trips recorded by [Traccar](https://www.traccar.org/) on an OpenStreetMap map.

A Python script reads positions from the Traccar MariaDB database, splits them into
trips, simplifies the tracks and writes one JSON file per year. A static Leaflet page
displays them, so the database is not queried when the map is opened.

```
MariaDB (tc_positions) -> export.py (cron) -> JSON files -> web server -> browser
```

## Features
- All trips on one map, filtered by year, month, date range or minimum distance
- Trip list with distance, duration and max speed
- Totals for the selected period
- Incremental updates
- Login page (Apache `mod_auth_form`), users kept in an htpasswd file; log out at `/logout`

## Trip rules
A trip is a run of valid fixes without `ignition: false`. A gap longer than
`stop_minutes` ends it, and trips shorter than `min_distance_m` are dropped.

## Requirements
Python 3.9+, MariaDB, a web server (the example uses Apache).

## Install
The examples use `/home/USER/src/traccar-trips` and `/var/www/trips`.

```sh
git clone https://github.com/billygr/traccar-trips.git /home/USER/src/traccar-trips
cd /home/USER/src/traccar-trips
/usr/bin/python3 -m venv /home/USER/src/traccar-trips
source bin/activate
pip install PyMySQL
```

Create a read-only database user:

```sql
CREATE USER 'trips'@'localhost' IDENTIFIED BY 'your-password';
GRANT SELECT ON traccar.tc_positions TO 'trips'@'localhost';
```

Create the config and set the password and `device_id`:

```sh
cp config.example.ini config.ini
chmod 600 config.ini
vi config.ini
```

Create the web root and run the first export:

```sh
sudo mkdir -p /var/www/trips/data
sudo cp www/* /var/www/trips/
sudo chown USER: /var/www/trips/data
python export.py --full
```

Set up the site, adjusting the domain and certificate paths:

```sh
sudo htpasswd -B -c /etc/apache2/trips.htpasswd USER
openssl rand -base64 32 | sudo tee /etc/apache2/trips.session-key >/dev/null
sudo chmod 600 /etc/apache2/trips.session-key
sudo cp apache-vhost.example.conf /etc/apache2/sites-available/trips.conf
sudo vi /etc/apache2/sites-available/trips.conf
sudo a2enmod ssl headers deflate authn_file auth_form request session session_cookie session_crypto macro
sudo a2ensite trips
sudo apache2ctl configtest
sudo systemctl restart apache2
```

Add to the crontab:

```
*/15 * * * * /usr/bin/flock -n /home/USER/src/traccar-trips/.lock /home/USER/src/traccar-trips/bin/python /home/USER/src/traccar-trips/export.py >/dev/null
```

## Notes
- The trip files show where you live and when you travel. Keep the site behind authentication.
- Times are shown in Europe/Athens. Change `TZ` in `www/index.html` and `timezone` in `config.ini`.
- After changing trip settings, run `export.py --full`. The same applies to positions edited or deleted in Traccar.
- The background map comes from [OpenFreeMap](https://openfreemap.org/) vector tiles
  (OpenStreetMap data), with place names shown in English. The browser needs WebGL.

## License
MIT. Leaflet, MapLibre GL JS and MapLibre GL Leaflet are bundled under their own
licenses, see the license files in `www/`.
