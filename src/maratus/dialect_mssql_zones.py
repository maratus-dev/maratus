"""SQL Server's names of time zones: it converts by the zones of Windows (sys.time_zone_info), not by IANA names.

ZONES maps each IANA name to the Windows zone SQL Server converts it by, for the names whose conversion was checked to
give the same wall-clock time as the IANA zone (Python's zoneinfo) at every change of its offset and twice a month from
2000 to 2037 (SQL Server 2022, December 2026): the pairs come from CLDR's table of Windows zones (as .NET's
TimeZoneInfo.TryConvertIanaIdToWindowsId gives them), and a pair that differs anywhere in those years is left out (the
Windows zone has no record of an old change: Australia/Sydney in 2000; or not yet of a new one). SQL Server refuses a
model in a zone left out (dialect_mssql.py: local_time); tests/test_zones.py checks every pair again on the server.
"""
from __future__ import annotations

from sqlglot import exp

_BY_WINDOWS = {
    "AUS Central Standard Time": "Australia/Darwin Australia/North",
    "Afghanistan Standard Time": "Asia/Kabul",
    "Alaskan Standard Time": "America/Anchorage America/Juneau America/Nome America/Sitka America/Yakutat US/Alaska",
    "Aleutian Standard Time": "America/Adak America/Atka US/Aleutian",
    "Altai Standard Time": "Asia/Barnaul",
    "Arab Standard Time": "Asia/Aden Asia/Bahrain Asia/Kuwait Asia/Qatar Asia/Riyadh",
    "Arabian Standard Time": "Asia/Dubai Asia/Muscat Etc/GMT-4",
    "Argentina Standard Time": "America/Argentina/Buenos_Aires America/Argentina/Cordoba America/Buenos_Aires America/Cordoba America/Rosario",
    "Astrakhan Standard Time": "Europe/Astrakhan Europe/Ulyanovsk",
    "Atlantic Standard Time": "America/Glace_Bay America/Halifax America/Thule Atlantic/Bermuda Canada/Atlantic",
    "Azerbaijan Standard Time": "Asia/Baku",
    "Azores Standard Time": "Atlantic/Azores",
    "Bangladesh Standard Time": "Asia/Dacca Asia/Dhaka",
    "Belarus Standard Time": "Europe/Minsk",
    "Bougainville Standard Time": "Pacific/Bougainville",
    "Canada Central Standard Time": "America/Regina America/Swift_Current Canada/Saskatchewan",
    "Cape Verde Standard Time": "Atlantic/Cape_Verde Etc/GMT+1",
    "Caucasus Standard Time": "Asia/Yerevan",
    "Central America Standard Time": "America/Belize America/Costa_Rica America/El_Salvador Etc/GMT+6 Pacific/Galapagos",
    "Central Asia Standard Time": "Etc/GMT-6 Indian/Chagos",
    "Central Europe Standard Time": "Europe/Belgrade Europe/Bratislava Europe/Budapest Europe/Ljubljana Europe/Podgorica Europe/Prague Europe/Tirane",
    "Central European Standard Time": "Europe/Sarajevo Europe/Skopje Europe/Warsaw Europe/Zagreb Poland",
    "Central Pacific Standard Time": "Etc/GMT-11 Pacific/Efate Pacific/Guadalcanal Pacific/Kosrae Pacific/Noumea Pacific/Pohnpei Pacific/Ponape",
    "Central Standard Time": "America/Chicago America/Menominee America/North_Dakota/Center CST6CDT US/Central",
    "Chatham Islands Standard Time": "NZ-CHAT Pacific/Chatham",
    "China Standard Time": "Asia/Chongqing Asia/Chungking Asia/Harbin Asia/Hong_Kong Asia/Macao Asia/Macau Asia/Shanghai Hongkong PRC",
    "Dateline Standard Time": "Etc/GMT+12",
    "E. Africa Standard Time": (
        "Africa/Addis_Ababa Africa/Asmara Africa/Asmera Africa/Dar_es_Salaam Africa/Djibouti Africa/Kampala Africa/Mogadishu Africa/Nairobi "
        "Antarctica/Syowa Etc/GMT-3 Indian/Antananarivo Indian/Comoro Indian/Mayotte"
    ),
    "E. Australia Standard Time": "Australia/Brisbane Australia/Lindeman Australia/Queensland",
    "Easter Island Standard Time": "Chile/EasterIsland Pacific/Easter",
    "Eastern Standard Time": (
        "America/Detroit America/Kentucky/Louisville America/Louisville America/Montreal America/Nassau America/New_York America/Nipigon "
        "America/Thunder_Bay America/Toronto Canada/Eastern EST5EDT US/Eastern US/Michigan"
    ),
    "Ekaterinburg Standard Time": "Asia/Yekaterinburg",
    "FLE Standard Time": "Europe/Helsinki Europe/Kiev Europe/Kyiv Europe/Mariehamn Europe/Sofia Europe/Uzhgorod Europe/Zaporozhye",
    "GMT Standard Time": (
        "Atlantic/Canary Atlantic/Faeroe Atlantic/Faroe Atlantic/Madeira Eire Europe/Belfast Europe/Dublin Europe/Guernsey Europe/Isle_of_Man "
        "Europe/Jersey Europe/Lisbon Europe/London GB GB-Eire Portugal"
    ),
    "GTB Standard Time": "Asia/Nicosia Europe/Athens Europe/Bucharest Europe/Nicosia",
    "Greenwich Standard Time": (
        "Africa/Abidjan Africa/Accra Africa/Bamako Africa/Banjul Africa/Bissau Africa/Conakry Africa/Dakar Africa/Freetown Africa/Lome Africa/Monrovia "
        "Africa/Nouakchott Africa/Ouagadougou Africa/Timbuktu America/Danmarkshavn Atlantic/Reykjavik Atlantic/St_Helena Iceland"
    ),
    "Hawaiian Standard Time": "Etc/GMT+10 HST Pacific/Honolulu Pacific/Johnston Pacific/Rarotonga Pacific/Tahiti US/Hawaii",
    "India Standard Time": "Asia/Calcutta Asia/Kolkata",
    "Kaliningrad Standard Time": "Europe/Kaliningrad",
    "Korea Standard Time": "Asia/Seoul ROK",
    "Libya Standard Time": "Africa/Tripoli Libya",
    "Line Islands Standard Time": "Etc/GMT-14 Pacific/Kiritimati",
    "Magadan Standard Time": "Asia/Magadan",
    "Magallanes Standard Time": "America/Punta_Arenas",
    "Marquesas Standard Time": "Pacific/Marquesas",
    "Mauritius Standard Time": "Indian/Mauritius",
    "Mountain Standard Time": "America/Boise America/Denver America/Shiprock MST7MDT Navajo US/Mountain",
    "Myanmar Standard Time": "Asia/Rangoon Asia/Yangon Indian/Cocos",
    "N. Central Asia Standard Time": "Asia/Novosibirsk",
    "Namibia Standard Time": "Africa/Windhoek",
    "Nepal Standard Time": "Asia/Kathmandu Asia/Katmandu",
    "New Zealand Standard Time": "Antarctica/McMurdo Antarctica/South_Pole NZ Pacific/Auckland",
    "Newfoundland Standard Time": "America/St_Johns Canada/Newfoundland",
    "Norfolk Standard Time": "Pacific/Norfolk",
    "North Asia East Standard Time": "Asia/Irkutsk",
    "North Asia Standard Time": "Asia/Krasnoyarsk",
    "North Korea Standard Time": "Asia/Pyongyang",
    "Omsk Standard Time": "Asia/Omsk",
    "Pacific SA Standard Time": "America/Santiago Chile/Continental",
    "Pacific Standard Time": "America/Los_Angeles PST8PDT US/Pacific",
    "Pacific Standard Time (Mexico)": "America/Ensenada America/Santa_Isabel America/Tijuana Mexico/BajaNorte",
    "Romance Standard Time": "Africa/Ceuta Europe/Brussels Europe/Copenhagen Europe/Madrid Europe/Paris",
    "Russia Time Zone 10": "Asia/Srednekolymsk",
    "Russia Time Zone 11": "Asia/Anadyr Asia/Kamchatka",
    "Russia Time Zone 3": "Europe/Samara",
    "Russian Standard Time": "Europe/Kirov Europe/Moscow W-SU",
    "SA Eastern Standard Time": "America/Belem America/Cayenne America/Paramaribo Antarctica/Rothera Etc/GMT+3",
    "SA Pacific Standard Time": (
        "America/Atikokan America/Bogota America/Cayman America/Coral_Harbour America/Guayaquil America/Jamaica America/Lima America/Panama EST "
        "Etc/GMT+5 Jamaica"
    ),
    "SA Western Standard Time": (
        "America/Anguilla America/Antigua America/Aruba America/Barbados America/Blanc-Sablon America/Curacao America/Dominica America/Grenada "
        "America/Guadeloupe America/Guyana America/Kralendijk America/La_Paz America/Lower_Princes America/Manaus America/Marigot America/Martinique "
        "America/Montserrat America/Port_of_Spain America/Porto_Velho America/Puerto_Rico America/St_Barthelemy America/St_Kitts America/St_Lucia "
        "America/St_Thomas America/St_Vincent America/Tortola America/Virgin Brazil/West Etc/GMT+4"
    ),
    "SE Asia Standard Time": (
        "Asia/Bangkok Asia/Ho_Chi_Minh Asia/Jakarta Asia/Phnom_Penh Asia/Pontianak Asia/Saigon Asia/Vientiane Etc/GMT-7 Indian/Christmas"
    ),
    "Saint Pierre Standard Time": "America/Miquelon",
    "Sakhalin Standard Time": "Asia/Sakhalin",
    "Saratov Standard Time": "Europe/Saratov",
    "Singapore Standard Time": "Asia/Brunei Asia/Kuala_Lumpur Asia/Kuching Asia/Makassar Asia/Manila Asia/Singapore Asia/Ujung_Pandang Etc/GMT-8 Singapore",
    "South Africa Standard Time": (
        "Africa/Blantyre Africa/Bujumbura Africa/Gaborone Africa/Harare Africa/Johannesburg Africa/Kigali Africa/Lubumbashi Africa/Lusaka Africa/Maputo "
        "Africa/Maseru Africa/Mbabane Etc/GMT-2"
    ),
    "Taipei Standard Time": "Asia/Taipei ROC",
    "Tokyo Standard Time": "Asia/Jayapura Asia/Tokyo Etc/GMT-9 Japan Pacific/Palau",
    "Transbaikal Standard Time": "Asia/Chita",
    "US Eastern Standard Time": (
        "America/Fort_Wayne America/Indiana/Indianapolis America/Indiana/Marengo America/Indiana/Vevay America/Indianapolis US/East-Indiana"
    ),
    "US Mountain Standard Time": "America/Creston America/Dawson_Creek America/Hermosillo America/Phoenix Etc/GMT+7 MST US/Arizona",
    "UTC": "Etc/GMT Etc/GMT+0 Etc/GMT-0 Etc/GMT0 Etc/Greenwich Etc/UCT Etc/UTC Etc/Universal Etc/Zulu GMT GMT+0 GMT-0 GMT0 Greenwich UCT UTC Universal Zulu",
    "UTC+12": "Etc/GMT-12 Kwajalein Pacific/Funafuti Pacific/Kwajalein Pacific/Majuro Pacific/Nauru Pacific/Tarawa Pacific/Wake Pacific/Wallis",
    "UTC+13": "Etc/GMT-13 Pacific/Enderbury Pacific/Kanton",
    "UTC-02": "Atlantic/South_Georgia Etc/GMT+2",
    "UTC-08": "Etc/GMT+8 Pacific/Pitcairn",
    "UTC-09": "Etc/GMT+9 Pacific/Gambier",
    "UTC-11": "Etc/GMT+11 Pacific/Midway Pacific/Niue Pacific/Pago_Pago Pacific/Samoa US/Samoa",
    "Venezuela Standard Time": "America/Caracas",
    "Vladivostok Standard Time": "Asia/Vladivostok",
    "W. Australia Standard Time": "Australia/Perth Australia/West",
    "W. Central Africa Standard Time": (
        "Africa/Algiers Africa/Bangui Africa/Brazzaville Africa/Douala Africa/Kinshasa Africa/Lagos Africa/Libreville Africa/Luanda Africa/Malabo "
        "Africa/Ndjamena Africa/Niamey Africa/Porto-Novo Etc/GMT-1"
    ),
    "W. Europe Standard Time": (
        "Arctic/Longyearbyen Atlantic/Jan_Mayen Europe/Amsterdam Europe/Andorra Europe/Berlin Europe/Busingen Europe/Gibraltar Europe/Luxembourg "
        "Europe/Malta Europe/Monaco Europe/Oslo Europe/Rome Europe/San_Marino Europe/Stockholm Europe/Vaduz Europe/Vatican Europe/Vienna Europe/Zurich"
    ),
    "West Asia Standard Time": "Asia/Ashgabat Asia/Ashkhabad Asia/Dushanbe Asia/Samarkand Asia/Tashkent Etc/GMT-5 Indian/Kerguelen Indian/Maldives",
    "West Pacific Standard Time": (
        "Antarctica/DumontDUrville Etc/GMT-10 Pacific/Chuuk Pacific/Guam Pacific/Port_Moresby Pacific/Saipan Pacific/Truk Pacific/Yap"
    ),
    "Yakutsk Standard Time": "Asia/Yakutsk",
    "Yukon Standard Time": "America/Dawson America/Whitehorse Canada/Yukon",
}
ZONES: dict[str, str] = {iana: windows for windows, names in _BY_WINDOWS.items() for iana in names.split()}


def windows_zone(zone: exp.Expr) -> exp.Expr:
    """The name AT TIME ZONE takes for a zone: of a text, refused when no zone of Windows converts as it does; of a value of the row, looked up
    for each row, a name that has none left as it is, which the server refuses by that name."""
    if isinstance(zone, exp.Literal):
        if (windows := ZONES.get(zone.this)) is None:
            from .errors import Conflict
            raise Conflict(f"timezone: SQL Server converts times by the zones of Windows, and none of them was found to convert {zone.this} as "
                           f"the IANA zone does (from 2000 on); this model cannot be read on SQL Server in that zone")
        return exp.Literal.string(windows)
    text = exp.Literal.string
    return exp.Case(ifs=[exp.If(this=exp.In(this=zone.copy(), expressions=[text(n) for n in names.split()]), true=text(w)) for w, names in _BY_WINDOWS.items()], default=zone.copy())
