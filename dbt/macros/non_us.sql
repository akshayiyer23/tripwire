{# Where a signal happened, in SQL, from the same place lists as tripwire.geo (Python):
   tests/test_scoring_sql.py keeps the two in sync. A text that names a US place counts as US
   ("New York and London"), like geo.find_place. #}

{% macro names_non_us(text) -%}
    regexp_matches(coalesce({{ text }}, ''), '(^|[^A-Za-z0-9_.])(British Columbia|United Kingdom|Latin America|Scandinavian|Asia Pacific|Switzerland|Netherlands|New Zealand|Scandinavia|Luxembourg|Manchester|Copenhagen|Barcelona|Sao Paulo|Australia|São Paulo|Frankfurt|Singapore|Vancouver|Hong Kong|Melbourne|Amsterdam|Stockholm|Rotterdam|Montreal|Brussels|Canadian|European|Portugal|Helsinki|Shanghai|Tel Aviv|Beijing|Belgium|Nordics|England|Toronto|Denmark|Germany|Austria|British|Hamburg|Britain|Calgary|Finland|Ireland|Ontario|Alberta|Nordic|Israel|Warsaw|Prague|France|Quebec|Norway|Geneva|Poland|Lisbon|German|Mumbai|Mexico|Europe|Berlin|Sweden|Brazil|Munich|Zurich|Madrid|Canada|Sydney|Vienna|Dublin|London|Tokyo|India|Dutch|Spain|Czech|Korea|Milan|Dubai|Paris|Italy|Japan|China|Seoul|Saudi|Oslo|Rome|EMEA|U\.K\.|APAC|Asia|UK)([^A-Za-z0-9_]|$)')
{%- endmacro %}

{% macro names_us(text) -%}
    (regexp_matches(coalesce({{ text }}, ''), '(^|[^A-Za-z0-9_.])(District of Columbia|Washington, D\.C\.|North Carolina|Silicon Valley|South Carolina|Salt Lake City|North American|New Hampshire|Massachusetts|San Francisco|United States|Newport Beach|North America|West Virginia|North Dakota|Pennsylvania|Conshohocken|Philadelphia|Santa Monica|Rhode Island|Indianapolis|South Dakota|Mississippi|Los Angeles|Kansas City|Minneapolis|Connecticut|San Antonio|New Jersey|nationwide|Washington|Scottsdale|Cincinnati|California|Pittsburgh|New Mexico|San Diego|Manhattan|Cleveland|Greenwich|Tennessee|Louisiana|Las Vegas|Baltimore|Charlotte|Nashville|Wisconsin|Minnesota|St\. Louis|Arkansas|Stamford|Missouri|US-based|Brooklyn|Illinois|New York|Maryland|Columbus|Bethesda|Sun Belt|Colorado|Virginia|Delaware|Oklahoma|Portland|Michigan|Kentucky|Nebraska|Bay Area|Indiana|Houston|Arizona|Alabama|Georgia|Midwest|Vermont|Montana|Atlanta|Midtown|Chicago|Orlando|Detroit|Florida|Phoenix|Raleigh|Wyoming|Seattle|Oregon|Boston|Alaska|Irvine|Nevada|Kansas|Dallas|Denver|Austin|Hawaii|Idaho|Texas|Miami|Tampa|Maine|U\.S\.|Ohio|Iowa|Utah|NYC|USA|DC)([^A-Za-z0-9_]|$)')
     or regexp_matches(coalesce({{ text }}, ''), '(,\s*|-)(AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC)(\s+\d{5})?($|[\s,;)/_-])'))
{%- endmacro %}

{# True when a signal happened outside the US: the source said so (Clay's country field), or its
   text names a non-US place and no US place. Non-US signals stay visible but never score. #}
{% macro is_non_us(geography, text) -%}
    (coalesce({{ geography }}, '') = 'non-US'
     or (coalesce({{ geography }}, '') <> 'US'
         and {{ names_non_us(text) }}
         and not {{ names_us(text) }}))
{%- endmacro %}
