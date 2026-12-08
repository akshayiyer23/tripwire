{# True when a signal happened outside the US: the source said so (Clay's country field), or its
   location / headline names a non-US place. The place list is geo.NON_US_PLACES in Python;
   tests/test_scoring_sql.py keeps the two in sync. #}
{% macro is_non_us(geography, text) -%}
    (coalesce({{ geography }}, '') = 'non-US'
     or regexp_matches(coalesce({{ text }}, ''), '(^|[^A-Za-z])(British Columbia|United Kingdom|Latin America|Asia Pacific|New Zealand|Netherlands|Switzerland|São Paulo|Sao Paulo|Manchester|Copenhagen|Luxembourg|Hong Kong|Vancouver|Frankfurt|Amsterdam|Rotterdam|Barcelona|Stockholm|Singapore|Australia|Melbourne|Tel Aviv|Canadian|Montreal|European|Brussels|Helsinki|Portugal|Shanghai|Ontario|Alberta|Toronto|Calgary|Britain|British|England|Ireland|Germany|Hamburg|Belgium|Denmark|Finland|Austria|Beijing|Canada|Quebec|Mexico|Brazil|Europe|U\.K\.|London|Dublin|France|German|Berlin|Munich|Madrid|Poland|Warsaw|Sweden|Norway|Zurich|Geneva|Vienna|Lisbon|Prague|Mumbai|Sydney|Israel|Paris|Dutch|Spain|Italy|Milan|Czech|Japan|Tokyo|China|Korea|Seoul|India|Dubai|Saudi|EMEA|Rome|Oslo|Asia|APAC|UK)([^A-Za-z]|$)'))
{%- endmacro %}
