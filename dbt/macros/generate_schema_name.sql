{# Use schema names as written (silver, gold, seeds) instead of dbt's default "main_silver".
   A backtest builds gold "as of" a past date into its own schema: --vars '{"gold_suffix": "_bt90"}'. #}
{% macro generate_schema_name(custom_schema_name, node) -%}
    {%- if custom_schema_name is none -%}{{ target.schema }}
    {%- elif custom_schema_name | trim == 'gold' and var('gold_suffix', none) -%}gold{{ var('gold_suffix') }}
    {%- else -%}{{ custom_schema_name | trim }}{%- endif -%}
{%- endmacro %}
