import requests
import urllib.parse as urlparse
from dotenv import load_dotenv, find_dotenv
import os
from time import sleep
from datetime import datetime
from zoneinfo import ZoneInfo
from peewee import *

# French timezone for all timestamps and departure anchoring
PARIS_TZ = ZoneInfo("Europe/Paris")

for var in ["TOMTOM_KEY", "ORIGINS", "DESTINATIONS", "COUNTRY"]:
    os.environ.pop(var, None)

# Anchor the .env lookup to the script directory so it works from cron (any CWD)
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
env_path = os.path.join(SCRIPT_DIR, ".env")
if not os.path.isfile(env_path):
    env_path = find_dotenv()
if not env_path:
    raise FileNotFoundError("No .env file found! Check its location.")
load_dotenv(env_path, override=True)

# Define starting and ending places in the same country
# strip each entry: ";"-separated values otherwise keep a leading space,
# which then mismatches route legs defined without it
origins = [o.strip() for o in os.getenv("ORIGINS").split(";") if o.strip()]
destinations = [d.strip() for d in os.getenv("DESTINATIONS").split(";") if d.strip()]
country = os.getenv("COUNTRY")

# API Key of Tomtom API
key = os.getenv("TOMTOM_KEY")  # API Key


def request_with_retry(requestUrl, params=None, maxRetries=3):
    """GET with retry on HTTP 429 (rate limit) and transient 5xx errors."""
    for attempt in range(maxRetries):
        response = requests.get(requestUrl, params=params)
        if response.status_code == 200:
            sleep(0.05)  # stay under the rate limit
            return response
        if response.status_code == 429 or response.status_code >= 500:
            waitSec = 2 ** attempt
            print("HTTP " + str(response.status_code) + ", retrying in " + str(waitSec) + "s")
            sleep(waitSec)
            continue
        print("Unexpected response : " + str(response.status_code))
        return None
    print("Giving up after " + str(maxRetries) + " attempts : " + requestUrl)
    return None


# Requesting Geocode of locations - format will be [(lat,lon),(lat,lon),...]
def geoCodeFromName(name, country, key):
    # Tomtom API to get Geocode from natural unstructured prompts
    baseUrl = "https://api.tomtom.com/search/2/geocode/"
    requestParams = (
        urlparse.quote(name) + ".json?" +
        "countrySet=" + urlparse.quote(country)
    )
    requestUrl = baseUrl + requestParams + "&key=" + key
    response = request_with_retry(requestUrl)

    if response is not None:
        # Get response's JSON
        jsonResult = response.json()
        print("There are " + str(len(jsonResult['results'])) + " results for " + name)

        if len(jsonResult['results']) > 0:
            # matchConfidence is an attribute that should give the best result
            bestResult = max(jsonResult['results'], key=lambda res: res["matchConfidence"]["score"])
            print("Best result : " + str(bestResult['position']['lat']) + " , " + str(bestResult['position']['lon']))
            return (bestResult['position']['lat'], bestResult['position']['lon'])
        else:
            print("Not found : " + name)
            return (0, 0)
    return (0, 0)


geoCodeOrigins = [geoCodeFromName(place, country, key) for place in origins]
geoCodeDestinations = [geoCodeFromName(place, country, key) for place in destinations]


def get_response(baseUrl, params):
    response = request_with_retry(baseUrl, params)
    if response is not None:
        # Get response's JSON
        jsonResult = response.json()
        return jsonResult['routes'][0]['summary']
    return None


baseUrl = "https://api.tomtom.com/routing/1/calculateRoute/"
# Prepare GET parameters; anchor the estimate to "now" in French local time
nowParis = datetime.now(PARIS_TZ)
requestParams = {"key": key, "departAt": nowParis.isoformat()}
print("Estimating routes for departure at " + nowParis.strftime("%Y-%m-%d %H:%M:%S %Z"))

aToBs = []
bToAs = []
# Add positions and json
for originName, departure in zip(origins, geoCodeOrigins):
    for destinationName, place in zip(destinations, geoCodeDestinations):
        baseUrlOriginToDestination = baseUrl + str(departure[0]) + "," + str(departure[1]) + ":" + str(place[0]) + "," + str(place[1]) + "/json?"
        baseUrlReverseTravel = baseUrl + str(place[0]) + "," + str(place[1]) + ":" + str(departure[0]) + "," + str(departure[1]) + "/json?"
        # FROM A TO B
        tmp = get_response(baseUrlOriginToDestination, requestParams)
        if tmp is not None:
            tmp['origin'] = originName
            tmp['destination'] = destinationName
            print("From " + tmp['origin'] + " to " + tmp['destination'] + " :")
            print(tmp)
            aToBs.append(tmp)
        # FROM B TO A
        tmp = get_response(baseUrlReverseTravel, requestParams)
        if tmp is not None:
            tmp['origin'] = destinationName
            tmp['destination'] = originName
            print("From " + tmp['origin'] + " to " + tmp['destination'] + " :")
            print(tmp)
            bToAs.append(tmp)


##This will create a Sqlite DB with a simple schema if needed and put result data in it

sqlite_db = SqliteDatabase(os.path.join(SCRIPT_DIR, 'my_app.db'), autoconnect=False)

class BaseModel(Model):
    """A base model that will use our Sqlite database."""
    class Meta:
        database = sqlite_db

class TravelHist(BaseModel):
    origin = TextField()
    destination = TextField()
    departureTime = DateTimeField()
    arrivalTime = DateTimeField()
    travelTimeMins = DoubleField()
    delayTimeMins = DoubleField()
    routeLengthKm = DoubleField()

sqlite_db.connect()
sqlite_db.create_tables([TravelHist])
for travel in aToBs + bToAs:
    TravelHist.insert(origin=travel['origin'], destination=travel['destination'], departureTime=travel['departureTime'],
                      arrivalTime=travel['arrivalTime'], travelTimeMins=travel['travelTimeInSeconds'] / 60,
                      delayTimeMins=travel['trafficDelayInSeconds'] / 60,
                      routeLengthKm=travel['lengthInMeters'] / 1000).execute()
sqlite_db.close()
