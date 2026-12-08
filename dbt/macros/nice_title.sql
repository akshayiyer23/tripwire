{# Job titles that arrive in ALL CAPS, in title case with acronyms kept (textfmt.nice_title in
   Python; tests/test_scoring_sql.py keeps the word lists equal). #}
{% macro nice_title(expr) -%}
    case
        when regexp_matches({{ expr }}, '[a-z]') then {{ expr }}
        else array_to_string(list_transform(string_split({{ expr }}, ' '), lambda w: case
            when lower(regexp_replace(w, '[,.;:()]', '', 'g')) in ('ai', 'bi', 'ceo', 'cfo', 'cio', 'cmbs', 'coo', 'cto', 'evp', 'fp&a', 'gis', 'hr', 'hvac', 'ii', 'iii', 'ir', 'it', 'lihtc', 'ml', 'nyc', 'reit', 'reo', 'svp', 'us', 'vp') then upper(w)
            when lower(w) in ('a', 'an', 'and', 'at', 'for', 'in', 'of', 'on', 'the', 'to') then lower(w)
            else upper(left(w, 1)) || lower(substr(w, 2))
        end), ' ')
    end
{%- endmacro %}
