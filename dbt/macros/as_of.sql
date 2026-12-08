{# The scoring date. Defaults to today; tests pin it with --vars '{"as_of": "2026-12-07"}'. #}
{% macro as_of() -%}
    {%- if var('as_of', none) -%}cast('{{ var("as_of") }}' as date){%- else -%}current_date{%- endif -%}
{%- endmacro %}
