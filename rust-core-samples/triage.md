# rust vs python triage — all 77 shipped presets, 1200px, seed 343

psnr/ssim are triage ranking only, never a gate (design §6).
ssim is a uniform-window (11x11 box) approximation, per channel,
averaged — close to skimage in ranking, not identical in value.
identical renders score psnr inf / ssim 1.000.

| preset | psnr | ssim | identical |
|---|---|---|---|
| five_fathoms_below_the_typeface | 11.3 | 0.008 | no |
| seven_transmissions_from_the_omega_sea | 15.3 | 0.036 | no |
| the_fog_files_its_report | 12.0 | 0.084 | no |
| inventory_of_haunted_frequencies | 14.1 | 0.087 | no |
| roman_static | 15.7 | 0.115 | no |
| omega_drowning | 19.2 | 0.137 | no |
| eight_layers_of_accountable_damp | 22.8 | 0.143 | no |
| matrix_funeral | 12.9 | 0.150 | no |
| pressure_gauge_heaven | 18.5 | 0.181 | no |
| cathedral_of_broken_transmissions | 19.6 | 0.186 | no |
| the_automata_eat_the_city | 8.3 | 0.193 | no |
| feedback_chapel | 18.0 | 0.203 | no |
| jpeg_last_rites | 10.4 | 0.220 | no |
| six_psalms_for_broken_halftone | 12.9 | 0.275 | no |
| spore_accounting | 20.4 | 0.284 | no |
| low_tide_vigil | 24.4 | 0.313 | no |
| schwa_mirage | 20.7 | 0.336 | no |
| fungal_ledger | 21.4 | 0.343 | no |
| the_choir_inverts_at_midnight | 25.0 | 0.348 | no |
| heat_stroke_noir | 11.7 | 0.368 | no |
| choir_malfunction | 24.5 | 0.399 | no |
| inverse_psalter | 21.2 | 0.406 | no |
| seven_sorrows_of_the_color_wheel | 18.2 | 0.442 | no |
| the_inventory_of_unquiet_vowels | 21.1 | 0.456 | no |
| the_cathedral_eats_its_own_echo | 17.3 | 0.468 | no |
| bad_reception_mass | 26.8 | 0.484 | no |
| stained_glass_funeral | 25.6 | 0.498 | no |
| pale_transmission | 26.4 | 0.504 | no |
| transmission_from_the_mildew_garden | 25.5 | 0.510 | no |
| the_bureau_of_decay | 18.6 | 0.514 | no |
| slight_tide | 25.0 | 0.523 | no |
| dot_matrix_requiem | 22.5 | 0.535 | no |
| projector_heat_death | 17.9 | 0.544 | no |
| printer_possession | 25.5 | 0.546 | no |
| the_spores_hold_a_census | 24.9 | 0.563 | no |
| vhs_ghost | 16.7 | 0.575 | no |
| ledger_of_worms | 27.0 | 0.584 | no |
| fog_numerals | 25.5 | 0.596 | no |
| six_movements_for_dying_projector | 25.3 | 0.609 | no |
| riso_misprint | 16.3 | 0.611 | no |
| whisper_ledger | 28.3 | 0.611 | no |
| the_palindrome_eats_its_own_tail | 23.9 | 0.614 | no |
| concrete_tide | 27.2 | 0.625 | no |
| oracle_indigestion | 31.6 | 0.633 | no |
| the_bureaucrat_of_broken_glass | 20.3 | 0.638 | no |
| faint_watermark | 25.6 | 0.652 | no |
| vowel_collapse | 25.4 | 0.665 | no |
| baroque_machine | 31.9 | 0.666 | no |
| hush_of_the_archives | 25.3 | 0.673 | no |
| halftone_autopsy | 20.2 | 0.700 | no |
| wet_socks | 34.7 | 0.701 | no |
| soft_static_litany | 31.4 | 0.721 | no |
| the_receipt_becomes_the_ghost | 28.5 | 0.729 | no |
| veil_of_minor_spores | 31.3 | 0.731 | no |
| the_ledger_grows_teeth | 26.2 | 0.738 | no |
| quiet_misprint | 31.4 | 0.771 | no |
| dim_palindrome | 27.3 | 0.780 | no |
| nine_forms_of_signal_rot | 31.4 | 0.804 | no |
| the_projector_learns_to_grieve | 31.5 | 0.805 | no |
| grave_transmission | 26.0 | 0.812 | no |
| slow_tv_riot | 30.2 | 0.816 | no |
| the_mildew_writes_a_symphony | 28.8 | 0.834 | no |
| petri_elegy | 35.4 | 0.874 | no |
| transmission_erosion | 33.5 | 0.895 | no |
| currency_rot | 38.0 | 0.909 | no |
| procession_of_the_unprintable | 26.2 | 0.921 | no |
| apostle_static | 36.2 | 0.922 | no |
| esophagus_of_light | 33.8 | 0.941 | no |
| two_bit_apocalypse | 31.9 | 0.963 | no |
| concrete_psalm | 44.4 | 0.969 | no |
| braille_seance | 25.8 | 0.972 | no |
| stutter_evangelism | 40.6 | 0.973 | no |
| the_city_remembers_its_static | 46.7 | 0.974 | no |
| mildew_sonata | 60.5 | 1.000 | no |
| spectral_receipt | 49.6 | 1.000 | no |
| damp_palindrome | inf | 1.000 | yes |
| meat_fax | inf | 1.000 | yes |

2/77 byte-identical. worst ssim 0.008 (five_fathoms_below_the_typeface), best non-identical ssim 1.000.
