"""撮った画面を切り詰めて縮め、docs/screens/ に置く。

使い方: python3 export.py <撮った画像のフォルダ> <出力先>
"""
import os
import sys

from PIL import Image, ImageChops

S, out = (os.path.join(p, '') for p in sys.argv[1:3])
M='''M01-home s01_home
M01-home-match-active s01b_home_match_active
M02-camera s02_camera
M02-camera-error s02c_camera_error
M02-web-photo s02d_web_photo_input
M03-detecting s03_detecting
M04-recognition-open s04_recognition_open
M04-tile-picker 13_tile_picker
M04-dialog-meld s04_meld_dialog
M04-dialog-switch s04_switch_dialog
M04-dialog-remove-tile s04_remove_tile_dialog
M04a-score s04a_score_full
M04b-wait s04b_wait_full
M04c-discard s04c_discard_full
M04d-call s04d_call_full 2420
M04d-call-detail s04e_call_detail
M05-match-home 02_match_home
M05-dialog-draw s05b_draw_dialog
M05-dialog-end 02b_match_end
M06a-riichi s06a_riichi
M06b-dora s06b_dora
M06c-ura s06c_ura
M06d-match-result s06d_match_result
M07-north-count s07_north_count
M08-history 04_history
M09-history-detail s11_history_detail
M10-settings s08_settings
M10-dialog-delete-history s08b_delete_history
M11-rules 04c_rules
M12-ai-usage 05_ai_usage
M13-help 04b_help
M14-ai-chat 06_ai_chat
M14-ai-chat-error 06b_ai_error
M15-box-editor 15_box_editor
M16-crop 14_crop
M20-developer s20_developer_settings
M21-ai-templates 16_ai_templates
M22-training s21_training_camera
W01-top w01_top
W02-score-ui w02_score_ui
W06-admin-login w03_admin_login'''
shots = [line.split() for line in M.splitlines()]
missing = [name for _, name, *_ in shots if not os.path.isfile(S + name + '.png')]
if missing:
    sys.exit(f'撮れていない画面: {missing}')
os.makedirs(out, exist_ok=True)
changed = []
for target, name, *height in shots:
    mobile = target.startswith('M')
    image = Image.open(S + name + '.png').convert('RGB')
    if height:
        image = image.crop((0, 0, image.width, int(height[0])))
    corner = image.getpixel((3, image.height - 3))
    used = ImageChops.difference(image, Image.new('RGB', image.size, corner)).getbbox()
    if mobile and used and 'dialog' not in target:
        image = image.crop((0, 0, image.width, min(image.height, used[3] + 40)))
    width = 480 if mobile else 900
    size = (width, round(image.height * width / image.width))
    image = image.resize(size, Image.LANCZOS).quantize(160, dither=0)
    path = out + target + '.png'
    if os.path.isfile(path):
        with Image.open(path) as old:
            same = old.size == image.size and (
                old.convert('RGB').tobytes() == image.convert('RGB').tobytes()
            )
        if same:
            continue
    image.save(path, optimize=True)
    changed.append(target)
print(f'{len(shots)} 画面のうち {len(changed)} 枚を更新: {" ".join(changed)}')
