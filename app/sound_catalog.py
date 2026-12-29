"""Danh mục hiệu ứng dựng sẵn: tên, cụm từ báo hiệu, và cách tìm clip cho từng loại.

``triggers`` cố ý rộng hơn mức chỉ-dùng-luật: mỗi chỗ khớp còn qua model cảnh
(app/scene_model.py) mới được đặt. ``sound`` là mô tả tiếng Anh, dùng cho cả câu hỏi
gửi model lẫn việc chấm clip tải về (scripts/build_sound_library.py)."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CatalogEffect:
    marker: str
    sound: str
    queries: tuple[str, ...]
    triggers: str
    max_seconds: float = 4.0
    gain_db: float = 0.0
    aliases: tuple[str, ...] = ()


CATALOG: tuple[CatalogEffect, ...] = (
    CatalogEffect("Đóng cửa", "a door slamming shut", ("door slam", "door close slam wood"),
                  "đóng sầm cửa, sập cửa, cửa đóng sầm, đóng sầm lại, đóng cửa lại, khép cửa lại, đóng cửa phòng, "
                  "cánh cửa đóng lại, cửa phòng đóng lại, cửa sập lại, cửa đóng lại", 2.5, aliases=("door",)),
    CatalogEffect("Mở cửa", "an old door creaking open", ("door creak open", "creaky door open", "squeaky wooden door"),
                  "đẩy cửa ra, đẩy cửa bước vào, đẩy cửa đi vào, mở cửa ra, mở cửa phòng, mở cửa bước, cửa mở ra, "
                  "cửa phòng mở ra, cửa bị đẩy ra, kẽo kẹt, cót két, cọt kẹt, két một tiếng", 3.5),
    CatalogEffect("Gõ cửa", "knocking on a wooden door", ("knocking door", "door knock wood"),
                  "gõ cửa, tiếng gõ cửa, đập cửa, cốc cốc, cộc cộc", 3.0),
    CatalogEffect("Bước chân", "footsteps walking on a hard floor", ("footsteps corridor", "footsteps wood floor", "footsteps concrete walking"),
                  "tiếng bước chân, bước chân vang lên, tiếng chân, tiếng giày", 4.0),
    CatalogEffect("Chạy", "a person running, fast footsteps", ("running footsteps", "footsteps running fast"),
                  "co giò chạy, vắt chân lên cổ, bỏ chạy, lao vụt đi, chạy như điên, chạy thục mạng, co cẳng chạy, chạy như bay", 3.5),
    CatalogEffect("Cười", "a man laughing out loud", ("man laughing", "male laugh loud", "laughter man"),
                  "cười ha hả, cười lớn, cười phá lên, cười to, cười sằng sặc, phá lên cười, bật cười lớn, cười vang, "
                  "ngửa mặt lên trời cười, cười điên cuồng, cười ha ha", 3.5),
    CatalogEffect("Nữ khóc", "a woman crying and sobbing", ("woman crying", "female sobbing", "girl crying sob"),
                  "cô khóc nức nở, cô bật khóc, cô òa khóc, nàng khóc, nàng bật khóc, nàng òa khóc, cô gái khóc, "
                  "cô bé khóc, người phụ nữ khóc, bà khóc, tiếng khóc của phụ nữ, tiếng khóc của người phụ nữ, "
                  "bật khóc nức nở, khóc nức nở, khóc thút thít, òa khóc, khóc nấc", 4.0),
    CatalogEffect("Trẻ con khóc", "a baby crying", ("baby crying", "infant cry"),
                  "tiếng trẻ con khóc, đứa bé khóc, tiếng khóc trẻ con, tiếng khóc của trẻ, trẻ sơ sinh khóc, "
                  "đứa trẻ khóc, em bé khóc, tiếng trẻ sơ sinh", 3.5),
    CatalogEffect("Trẻ con cười", "a child giggling", ("child giggle", "kid laughing", "little girl laugh"),
                  "tiếng cười trẻ con, tiếng cười của trẻ, cười khúc khích, cười khanh khách, tiếng trẻ con cười", 3.0),
    CatalogEffect("Tiếng hét", "a person screaming in terror", ("scream horror", "female scream", "man scream pain"),
                  "hét thất thanh, hét lên thảm thiết, tiếng la hét, gào thét, tiếng hét, hét toáng lên, "
                  "tiếng kêu thảm thiết, tiếng gào thét, kêu thảm một tiếng, hét thảm, tiếng thét, thét chói tai, hét chói tai", 2.8, -2.0,
                  aliases=("hét", "la hét")),
    CatalogEffect("Hít thở", "a person breathing heavily, gasping", ("heavy breathing", "gasp breath", "panting breath"),
                  "hít sâu một hơi, hít vào một hơi, hít một hơi thật sâu, thở hổn hển, thở dốc, thở hồng hộc, "
                  "hít một ngụm khí lạnh, hít một hơi lạnh, hít sâu", 3.0, aliases=("thở",)),
    CatalogEffect("Ho", "a person coughing", ("cough man", "coughing"),
                  "ho khan, ho sặc sụa, ho dữ dội, ho khù khụ, ho khẽ, ho nhẹ một tiếng, ho húng hắng, ho ra máu", 2.5),
    CatalogEffect("Tim đập", "a heartbeat thumping", ("heartbeat", "heart beat slow"),
                  "tim đập thình thịch, tim đập loạn, tim đập nhanh, tim đập mạnh, tiếng tim đập, trái tim đập, "
                  "nhịp tim tăng, tim đập dồn dập, tim như muốn nhảy", 4.0),
    CatalogEffect("Run rẩy", "a person shivering, teeth chattering", ("teeth chattering", "shivering cold breath"),
                  "run cầm cập, run lẩy bẩy, rùng mình một cái, răng va vào nhau, răng va lập cập, hàm răng đánh lập cập", 2.8,
                  aliases=("run", "tiếng lạnh run")),
    CatalogEffect("Tát", "a face slap", ("slap face", "slap hard"),
                  "tát một cái, giáng một cái tát, tiếng tát, cái tát, tát thẳng vào mặt, tát vào mặt, bốp một tiếng", 1.5),
    CatalogEffect("Cú đấm", "a punch, body hit impact", ("punch hit", "punch body impact", "fight punch"),
                  "đấm một cú, tung một cú đấm, đấm thẳng vào, đấm vào mặt, cú đấm nện, một quyền đánh, đấm bay, "
                  "đá bay, một cước đá, đá văng, tung một cú đá, một quyền nện", 1.5),
    CatalogEffect("Ngã xuống", "a body falling on the ground with a thud", ("body fall", "body thud ground", "heavy thud fall"),
                  "ngã xuống đất, ngã lăn ra đất, đổ gục xuống, ngã phịch, ngã nhào xuống, rơi bịch xuống, "
                  "phịch một tiếng, bịch một tiếng, ngã sầm xuống, quỵ xuống đất", 1.8),
    CatalogEffect("Rút kiếm", "a sword being drawn from its sheath", ("sword draw", "sword unsheathe", "blade unsheath"),
                  "rút kiếm, rút đao, rút trường kiếm, tuốt kiếm, tuốt đao, kiếm rời vỏ, kiếm ra khỏi vỏ, "
                  "trường đao ra khỏi vỏ, rút thanh kiếm, rút con dao, rút thanh đao, đao ra khỏi vỏ", 1.8),
    CatalogEffect("Kiếm va chạm", "swords clashing, metal blades hitting", ("sword clash", "sword fight metal", "blade clash"),
                  "tiếng kim loại va chạm, kiếm va vào, binh khí va chạm, đao kiếm va chạm, leng keng, keng một tiếng, "
                  "lưỡi đao chém vào, lưỡi kiếm chém, tia lửa bắn, tiếng binh khí", 2.5),
    CatalogEffect("Vung kiếm", "a fast whoosh of a blade cutting the air", ("whoosh swing", "sword swing whoosh", "swish fast"),
                  "vung kiếm, vung đao, chém ra một kiếm, chém một đao, một kiếm chém, một đao chém, kiếm khí, đao khí, "
                  "vút một tiếng, tiếng xé gió, xé gió", 1.5),
    CatalogEffect("Súng nổ", "a single gunshot", ("gunshot single", "pistol shot", "rifle shot"),
                  "tiếng súng, súng nổ, nổ súng, bóp cò, đoàng, pằng", 2.0, -1.0),
    CatalogEffect("Súng liên thanh", "machine gun automatic fire", ("machine gun burst", "automatic gun fire", "assault rifle burst"),
                  "súng máy, xả súng, quét súng, nã đạn, tiếng súng dày đặc, tiếng súng liên thanh, mưa đạn, bắn xối xả", 2.5, -2.0),
    CatalogEffect("Vụ nổ", "a big explosion", ("explosion big", "explosion blast distant", "bomb explosion"),
                  "phát nổ, nổ tung, vụ nổ, tiếng nổ, nổ vang, ầm một tiếng, ầm ầm, oanh một tiếng, nổ mạnh, ầm vang", 4.0, 0.0,
                  aliases=("nổ",)),
    CatalogEffect("Sụp đổ", "a building collapsing, falling rubble and debris", ("rubble collapse", "building collapse debris", "rocks falling"),
                  "sụp đổ, đổ sập, sập xuống, đổ ầm xuống, đất đá rơi, sụp xuống", 4.0),
    CatalogEffect("Kính vỡ", "glass shattering", ("glass break", "glass shatter window"),
                  "kính vỡ, cửa sổ vỡ, vỡ tan tành, tiếng vỡ, thủy tinh vỡ, vỡ choang, choang một tiếng, vỡ tan, đập vỡ", 2.2),
    CatalogEffect("Lửa cháy", "fire burning and crackling", ("fire crackling", "campfire crackle", "fire burning"),
                  "ngọn lửa bùng lên, lửa cháy, bốc cháy, đống lửa, ngọn lửa bốc, lửa bùng, bùng cháy, bếp lửa", 5.0),
    CatalogEffect("Sấm sét", "thunder and lightning strike", ("thunder clap", "thunder strike", "thunder rumble"),
                  "tiếng sấm, sấm rền, sấm nổ, sét đánh, tia sét, sấm sét, lôi điện, tia chớp, sấm vang", 5.0, 0.0,
                  aliases=("sấm", "sét")),
    CatalogEffect("Mưa", "heavy rain falling", ("heavy rain", "rain falling roof"),
                  "mưa trút xuống, mưa như trút, tiếng mưa, mưa rơi, mưa lớn, mưa to, trời mưa, cơn mưa, đổ mưa", 6.0),
    CatalogEffect("Gió rít", "howling wind", ("wind howling", "strong wind howl"),
                  "gió rít, gió lạnh thổi, cuồng phong, gió gào, tiếng gió, gió lốc, gió lớn thổi, gió âm, trận gió lạnh, cơn gió lạnh", 5.0),
    CatalogEffect("Nước bắn", "a big water splash", ("water splash big", "splash jump water"),
                  "rơi xuống nước, nhảy xuống nước, ngã xuống nước, ùm một tiếng, tõm một tiếng, nước bắn tung, rơi xuống sông, rơi xuống hồ, rơi xuống biển", 2.5),
    CatalogEffect("Sóng biển", "ocean waves crashing", ("ocean waves crashing", "sea waves shore"),
                  "sóng biển, sóng vỗ, tiếng sóng, sóng đánh", 5.0),
    CatalogEffect("Quái vật gầm", "a monster roaring", ("monster roar", "creature growl roar", "beast roar"),
                  "gầm lên một tiếng, tiếng gầm, gầm rú, gầm thét, rống lên, tiếng rống, tiếng gào của quái vật, gầm gừ, tiếng thú gầm", 3.0),
    CatalogEffect("Sói tru", "a wolf howling", ("wolf howl", "wolves howling"),
                  "sói tru, tiếng sói, tiếng tru, tru lên", 4.0),
    CatalogEffect("Chó sủa", "a dog barking", ("dog bark", "dog barking angry"),
                  "chó sủa, tiếng sủa, sủa vang, sủa inh ỏi, sủa ầm ĩ, gâu gâu", 2.5),
    CatalogEffect("Mèo kêu", "a cat meowing", ("cat meow",), "mèo kêu, tiếng mèo, meo meo, meo một tiếng, kêu meo", 1.8),
    CatalogEffect("Quạ kêu", "crows cawing", ("crow caw", "raven crow"), "quạ kêu, tiếng quạ, con quạ, đàn quạ, quạ đen", 3.0),
    CatalogEffect("Vó ngựa", "horses galloping", ("horse gallop", "horse hooves"),
                  "vó ngựa, tiếng vó ngựa, phi ngựa, thúc ngựa, ngựa phi, cưỡi ngựa", 4.0),
    CatalogEffect("Điện thoại reo", "a phone ringing", ("phone ring", "cell phone ringtone", "mobile phone ringing"),
                  "điện thoại reo, chuông điện thoại, điện thoại vang lên, điện thoại đổ chuông, tiếng chuông điện thoại, "
                  "điện thoại bỗng reo, điện thoại rung, chuông reo", 3.0, -2.0),
    CatalogEffect("Chuông thông báo", "a short bright notification chime", ("notification ding", "ui chime bell", "ding notification"),
                  "đinh một tiếng, tiếng đinh, ting một tiếng, tiếng nhắc nhở của hệ thống, thông báo của hệ thống vang lên, "
                  "giọng nói của hệ thống, âm thanh hệ thống, tiếng thông báo, tiếng chuông thông báo, tin nhắn mới", 1.8, -3.0),
    CatalogEffect("Chuông chùa", "a large temple bell tolling", ("temple bell", "church bell toll", "bell gong large"),
                  "tiếng chuông vang, chuông đồng, tiếng chuông chùa, hồi chuông, tiếng chuông ngân, tiếng chuông trầm", 5.0),
    CatalogEffect("Đồng hồ", "a clock ticking", ("clock ticking", "tick tock clock"),
                  "tích tắc, kim đồng hồ, tiếng đồng hồ, đồng hồ treo tường", 4.0),
    CatalogEffect("Động cơ xe", "a car engine starting and driving off", ("car engine start", "car start drive"),
                  "nổ máy, khởi động xe, tiếng động cơ, đạp ga, động cơ gầm, khởi động động cơ", 4.0),
    CatalogEffect("Phanh gấp", "car tires screeching, hard brake", ("tire screech", "car brake skid"),
                  "phanh gấp, đạp phanh, thắng gấp, tiếng phanh, phanh két", 2.5),
    CatalogEffect("Còi báo động", "an alarm siren", ("alarm siren", "police siren", "warning alarm"),
                  "còi báo động, tiếng còi, còi cảnh sát, chuông báo động, tiếng báo động, còi hụ", 4.0, -3.0),
    CatalogEffect("Radio nhiễu", "radio static noise", ("radio static", "radio noise tuning", "white noise static"),
                  "tiếng rè rè, tạp âm rè rè, sóng nhiễu, tiếng nhiễu sóng, radio rè, xẹt xẹt, tiếng xè xè, bộ đàm vang lên, tiếng rè", 2.5, -2.0,
                  aliases=("radio", "nhiễu")),
    CatalogEffect("Điện giật", "electric sparks zapping", ("electric spark", "electricity zap", "electric arc"),
                  "tia điện, dòng điện, điện giật, hồ quang điện, phóng điện", 2.0),
    CatalogEffect("Xích sắt", "metal chains rattling", ("chain rattle", "chains metal drag"),
                  "xích sắt, tiếng xích, dây xích, xiềng xích, xiềng sắt", 2.5),
    CatalogEffect("Xương gãy", "bones cracking and breaking", ("bone crack", "bone break crunch"),
                  "xương gãy, rắc một tiếng, tiếng xương, gãy xương, răng rắc, bẻ gãy cổ, gãy lìa", 1.5),
    CatalogEffect("Vỗ tay", "an audience applauding", ("applause crowd", "audience clapping"),
                  "vỗ tay, tiếng vỗ tay, tràng pháo tay", 3.5),
    CatalogEffect("Đám đông reo hò", "a crowd cheering", ("crowd cheer", "crowd cheering stadium"),
                  "reo hò, hoan hô, tiếng hò reo, hò reo, tiếng reo hò, hoan hô vang", 4.0),
    CatalogEffect("Đám đông xôn xao", "a crowd murmuring", ("crowd murmur", "crowd talking indoor walla"),
                  "xôn xao, bàn tán xôn xao, rì rầm, ồ lên, xì xào bàn tán, tiếng ồn ào, huyên náo", 4.0),
    CatalogEffect("Gõ bàn phím", "typing on a computer keyboard", ("keyboard typing", "computer typing"),
                  "gõ bàn phím, tiếng bàn phím, gõ phím, lạch cạch", 3.0),
    CatalogEffect("Thì thầm ma quái", "creepy ghostly whispering", ("creepy whisper", "ghost whisper", "whispers horror"),
                  "tiếng thì thầm, thì thầm bên tai, tiếng nỉ non, tiếng rên rỉ, tiếng thì thào, tiếng lẩm bẩm", 4.0),
    CatalogEffect("Dịch chuyển", "a magic teleport whoosh", ("teleport magic", "magic spell whoosh", "magic portal"),
                  "dịch chuyển tức thời, thuấn di, truyền tống, cổng không gian, trận pháp truyền tống, biến mất tại chỗ", 2.5),
)


def _key(text: str) -> str:
    return " ".join(text.casefold().split())


def find(marker_key: str) -> CatalogEffect | None:
    """Mục danh mục của một marker: trùng tên trước, rồi tới tên có chứa bí danh."""
    for effect in CATALOG:
        if _key(effect.marker) == marker_key:
            return effect
    padded = f" {marker_key} "
    best = None
    for effect in CATALOG:
        for name in (effect.marker, *effect.aliases):
            if f" {_key(name)} " in padded and (best is None or len(name) > best[0]):
                best = (len(name), effect)
    return best[1] if best else None
