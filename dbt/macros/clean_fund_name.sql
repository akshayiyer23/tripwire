{# A Form D headline starts with the fund's legal name. Drop the wrapper words a reader doesn't
   need: "North Haven Real Estate Fund XI Global-TE Feeder, L.P. raised ..." ->
   "North Haven Real Estate Fund XI Global raised ...". Only the name part changes. #}
{% macro clean_fund_name(headline) -%}
    case
        when regexp_matches({{ headline }}, '^.+? (launched|raised|has raised|opened|updated) ')
        then trim(
            regexp_replace(
                regexp_replace(
                    regexp_replace(
                        regexp_replace(
                            -- EDGAR's state tag first: "Sunrise Income Fund, LLC\DE" -> "..., LLC"
                            regexp_replace(
                                regexp_extract({{ headline }}, '^(.+?) (launched|raised|has raised|opened|updated) ', 1),
                                '\s*[\\/][A-Z]{2}/?$', ''),
                            -- "(Parallel-A)", "(Cayman Feeder)"
                            '\s*\((parallel|feeder|offshore|onshore|cayman|blocker|aiv|master)[^)]*\)', '', 'gi'),
                        -- "Cayman Feeder", "Offshore", "Parallel-B"
                        '[\s,-]+(cayman|offshore|onshore|feeder|blocker|aiv|master|parallel(-[a-z0-9]+)?)\b', '', 'gi'),
                    -- the legal tail: ", L.P.", ", LP", ", LLC", ", Ltd."
                    ',?\s+(L\.?P\.?|L\.?L\.?C\.?|Ltd\.?|Inc\.?)$', '', 'i'),
                -- tax-exempt / taxable sleeves: "Global-TE", "Global-T"
                '-(TE|T)$', '')
        ) || ' ' || regexp_extract({{ headline }}, '^.+? ((launched|raised|has raised|opened|updated) .*)$', 1)
        else {{ headline }}
    end
{%- endmacro %}
