import requests
import urllib.parse as urlparse
from dotenv import load_dotenv, find_dotenv
import os
from time import sleep
from peewee import *

for var in ["TOMTOM_KEY","ORIGINS","DESTINATIONS", "COUNTRY"]:
    os.environ.pop(var, None)

env_path = find_dotenv()
if not env_path:
    raise FileNotFoundError("⚠️ No .env file found! Check its location.")
load_dotenv(env_path, override=True)

#Define starting and ending places in the same country
origins = os.getenv("ORIGINS").split(";")
destinations = os.getenv("DESTINATIONS").split(";")
country = os.getenv("COUNTRY") 

# API Key of Tomtom API
key = os.getenv("TOMTOM_KEY")        # API Key


#Requesting Geocode of locations - format will be [(lat,lon),(lat,lon),...]
def geoCodeFromName(name, country, key):
    #Tomtom API to get Geocode from natural unstructured prompts
    baseUrl = "https://api.tomtom.com/search/2/geocode/"
    requestParams = (
        urlparse.quote(name) + ".json?" +
        "countrySet=" + urlparse.quote(country)
    )
    requestUrl = baseUrl + requestParams + "&key=" + key
    response = requests.get(requestUrl)
    
    if(response.status_code == 200):
        # Get response's JSON
        jsonResult = response.json()
        print("There are "+str(len(jsonResult['results']))+" results for " + place)
        
        if len(jsonResult['results']) > 0 :
            #matchConfidence is an attribute that should give the best result
            bestResult = max(jsonResult['results'], key=lambda res: res["matchConfidence"]["score"])
            return (bestResult['position']['lat'],bestResult['position']['lon'])
            print("Best results : " + str(bestResult['position']['lat']) + " , " + str(bestResult['position']['lon']))      
        else:
            print("Not found : "+place)
            return (0,0)
    else:
        print("Unexpected response : " + str(response.status_code))
        return (0,0)
    sleep(0.05) #Wait a little before querying again otherwise might result in HTTP 429
    
geoCodeOrigins = []
geoCodeDestinations = []
if isinstance(origins, list):
    for place in origins:
        geoCodeOrigins.append(geoCodeFromName(place, country, key))
else:
    geoCodeOrigins.append(geoCodeFromName(origins, country, key))
    origins = [origins]
if isinstance(destinations, list):
    for place in destinations:
        geoCodeDestinations.append(geoCodeFromName(place, country, key))
else: 
    geoCodeDestinations.append(geoCodeFromName(destinations, country, key))
    destinations = [destinations]


def get_response(baseUrl, params):
    response = requests.get(baseUrl,params=params)
        
    if(response.status_code == 200):
        # Get response's JSON
        jsonResult = response.json()
    else:
        print("Unexpected response : " + str(response.status_code))
        return 0
    #Wait a little before querying again otherwise might result in HTTP 429   
    sleep(0.05)
    return jsonResult['routes'][0]['summary']

baseUrl = "https://api.tomtom.com/routing/1/calculateRoute/"
#Prepare GET parameters
requestParams = {"key":key}
aToBs = []
bToAs = []
#Add positions and json
for departure in geoCodeOrigins:
    for place in geoCodeDestinations: 
        baseUrlOriginToDestination = baseUrl +str(departure[0])+","+str(departure[1])+":"+str(place[0])+","+str(place[1])+"/json?"
        baseUrlReverseTravel = baseUrl +str(place[0])+","+str(place[1])+":"+str(departure[0])+","+str(departure[1])+"/json?"
        #FROM B TO A
        tmp = get_response(baseUrlReverseTravel, requestParams)
        tmp['destination'] = destinations[geoCodeDestinations.index(place)]
        tmp['origin'] = origins[geoCodeOrigins.index(departure)]
        print("From "+ tmp['origin'] + " to "+tmp['destination']+" :")
        print(tmp)
        aToBs.append(tmp)
        #FROM B TO A
        tmp = get_response(baseUrlReverseTravel, requestParams)
        tmp['origin'] = destinations[geoCodeDestinations.index(place)]
        tmp['destination'] = origins[geoCodeOrigins.index(departure)]
        print("From "+ tmp['origin'] + " to "+tmp['destination']+" :")
        print(tmp)
        bToAs.append(tmp)


##This will create a Sqlite DB with a simple schema if needed and put result data in it

sqlite_db = SqliteDatabase('my_app.db', autoconnect=False)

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
for travel in aToBs+bToAs:
    TravelHist.insert(origin=travel['origin'], destination=travel['destination'], departureTime=travel['departureTime'],
                      arrivalTime=travel['arrivalTime'],travelTimeMins=travel['travelTimeInSeconds']/60,delayTimeMins=travel['trafficDelayInSeconds'],
                     routeLengthKm=travel['lengthInMeters']/1000).execute()
sqlite_db.close()