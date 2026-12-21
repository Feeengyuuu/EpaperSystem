"""Verified player photographs for Tencent's individual-sport scoreboards.

Match the sport, exact player name and Tencent flag. The provider's side ID
can represent a doubles pair, so it cannot be used as an athlete profile ID.
Only catalog URLs can be requested. No search terms or URL fragments come
from the match feed.
"""

from . import sources


WTT = "https://photofiles.worldtabletennis.com/wtt-media/photos/200px_webp/"
BWF = ("https://img.bwfbadminton.com/image/upload/t_96_player_profile/"
       "v1633938972/assets/players/thumbnail/")
WPBSA = "https://www.wpbsa.com/wp-content/uploads/"

# WTT rankings (200px), BWF player profile thumbnails by member ID, and the
# 150/170px srcset entries on WPBSA player pages. Lee Yi Bo's BWF photo
# is missing, so use his 中羽在线 profile (star_view.php?sid=2946).
PLAYERS = {
    "wtt": {
        "邱党": ("2", WTT + "114715_Headshot_R_QIU_Dang.webp"),
        "雨果": ("16", WTT + "115641_Headshot_R_Hugo_CALDERANO.webp"),
        "大藤沙月": ("18", WTT + "133405_Headshot_R_Satsuki%20ODO.webp"),
        "户上隼辅": ("18", WTT + "133694_HEADSHOT_R_Shunsuke_TOGAMI.webp"),
        "桥本帆乃香": ("18", WTT + "133000_Headshot_R_Honoka%20HASHIMOTO.webp"),
        "松岛辉空": ("18", WTT + "135996_Headshot_R_Sora%20MATSUSHIMA.webp"),
        "早田希娜": ("18", WTT + "123672_Headshot_R_HAYATA_Hina.webp"),
        "张本美和": ("18", WTT + "136711_Headshot_R_Miwa%20HARIMOTO.webp"),
        "张本智和": ("18", WTT + "123980_Headshot_R_Tomokazu%20HARIMOTO.webp"),
        "陈幸同": ("26", WTT + "121403_Headshot_R_CHEN_Xingtong.webp"),
        "陈熠": ("26", WTT + "132132_Headshot_R_CHEN_Yi.webp"),
        "蒯曼": ("26", WTT + "135049_Headshot_R_KUAI_Man.webp"),
        "林诗栋": ("26", WTT + "137237_Headshot_R_LIN_Shidong.webp"),
        "石洵瑶": ("26", WTT + "123120_HEADSHOT_R_SHI_Xunyao.webp"),
        "孙颖莎": ("26", WTT + "131163_HEADSHOT_R_SUN_Yingsha.webp"),
        "王楚钦": ("26", WTT + "121558_Headshot_R_WANG_Chuqin.webp"),
        "王曼昱": ("26", WTT + "121411_Headshot_R_WANG_Manyu.webp"),
        "王艺迪": ("26", WTT + "124110_Headshot_R_WANG_Yidi.webp"),
        "温瑞博": ("26", WTT + "203067_Headshot_R_WEN%20Ruibo.webp"),
        "周启豪": ("26", WTT + "119533_Headshot_R_ZHOU%20Qihao.webp"),
        "林昀儒": ("31", WTT + "121582_Headshot_R_LIN_Yun_Ju.webp"),
        "申裕斌": ("106", WTT + "123977_HEADSHOT_R_SHIN_Yubin.webp"),
        "张禹珍": ("106", WTT + "114936_Headshot_R_JANG_Woojin.webp"),
        "艾利克斯·勒布伦": ("144", WTT + "132992_HEADSHOT_R_LEBRUN_Alexis.webp"),
        "菲利克斯·勒布伦": ("144", WTT + "135977_HEADSHOT_R_Felix_LEBRUN.webp"),
        "费利克斯·勒布伦": ("144", WTT + "135977_HEADSHOT_R_Felix_LEBRUN.webp"),
        "莫雷加德": ("154", WTT + "122044_Headshot_R_MOREGARD_Truls.webp"),
    },
    "bwf": {
        "福岛由纪": ("18", BWF + "71023.png"),
        "山口茜": ("18", BWF + "96312.png"),
        "松本麻佑": ("18", BWF + "81609.png"),
        "陈柏阳": ("26", BWF + "93130.png"),
        "陈雨菲": ("26", BWF + "78778.png"),
        "冯彦哲": ("26", BWF + "65267.png"),
        "黄东萍": ("26", BWF + "89426.png"),
        "刘圣书": ("26", BWF + "81599.png"),
        "刘毅": ("26", BWF + "71223.png"),
        "谭宁": ("26", BWF + "59880.png"),
        "王祉怡": ("26", BWF + "61854.png"),
        "Yi Liu": ("26", BWF + "71223.png"),
        "王珮伃": ("31", BWF + "85668.png"),
        "周天成": ("31", BWF + "34810.png"),
        "法汉": ("85", BWF + "58089.png"),
        "查能蓬": ("101", BWF + "88024.png"),
        "东卡萨坦": ("101", BWF + "84839.png"),
        "凯特克利恩": ("101", BWF + "97446.png"),
        "米贾德": ("101", BWF + "76091.png"),
        "通萨": ("101", BWF + "60060.png"),
        "金元昊": ("106", BWF + "61444.png"),
        "奇东柱": ("106", BWF + "82494.png"),
        "徐承宰": ("106", BWF + "66513.png"),
        "郑那银": ("106", BWF + "99778.png"),
        "德尔吕": ("144", BWF + "70762.png"),
        "吉凯尔": ("144", BWF + "68544.png"),
        "安东森": ("152", BWF + "91554.png"),
        "普拉奈·谢蒂加尔": ("227", BWF + "82572.png"),
        "李易博": ("232", "https://www.badmintoncn.com/cbo_star/upstar/2946_1722413310.jpg"),
        "刘奕胜": ("232", BWF + "98815.png"),
        "刘毅生": ("232", BWF + "98815.png"),
        "吴世飞": ("232", BWF + "90768.png"),
        "伊祖丁": ("232", BWF + "94814.png"),
        "尤阳": ("232", BWF + "75014.png"),
    },
    "snooker": {
        "周跃龙": ("26", WPBSA + "Zhou-Yuelong-170x170.png"),
        "吴宜泽": ("26", WPBSA + "Wu-Yize-1-170x170.png"),
        "庞俊旭": ("26", WPBSA + "Pang-Junxu-1-170x170.png"),
        "吕昊天": ("26", WPBSA + "HAOTIAN-LYU-copy-170x170.png"),
        "赵心童": ("26", WPBSA + "Zhao-Xintong-170x170.png"),
        "江俊": ("26", WPBSA + "Jiang-170x170.png"),
        "龙泽煌": ("26", WPBSA + "Long-Zehuang-170x170.png"),
        "斯佳辉": ("26", WPBSA + "Si-Jiahui-copy-150x150.png"),
        "肖国栋": ("26", WPBSA + "Xiao-Guodong-1200x1200-copy-170x170.png"),
        "张安达": ("26", WPBSA + "Zhang1-170x170.png"),
        "张家玮": ("38", WPBSA + "Ka-Wai-Cheung-1200x1200-1-170x170.png"),
        "瓦菲": ("87", WPBSA + "Vafaei-170x170.png"),
        "纳萨": ("101", WPBSA + "Chatchapong-Nasa-1200x1200-copy-3-170x170.png"),
        "布雷塞尔": ("147", WPBSA + "Luca-Brceel-1200x1200-1-170x170.png"),
        "勒克莱尔": ("147", WPBSA + "Julien-Leclercq-170x170.png"),
        "巴拉诺夫斯基": ("150", WPBSA + "Baranowski-1200x1200-copy-2-170x170.png"),
        "马克·艾伦": ("beiaierlan", WPBSA + "Allen-170x170.png"),
        "希金斯": ("sugelan", WPBSA + "higgins-170x170.png"),
        "麦吉尔": ("sugelan", WPBSA + "Mcgill-170x170.png"),
        "马克·威廉姆斯": ("weiershi", WPBSA + "Mark-Williams-copy-150x150.png"),
        "凯伦·威尔逊": ("yinggelan", WPBSA + "WILSON_v1-170x170.png"),
        "霍金斯": ("yinggelan", WPBSA + "Barry-Hawkins-copy-150x150.png"),
        "福特": ("yinggelan", WPBSA + "Tom-Ford-copy-170x170.png"),
        "加里·威尔逊": ("yinggelan", WPBSA + "Gary-Wilson-copy-150x150.png"),
        "卡林顿": ("yinggelan", WPBSA + "Stuart-Carrington-150x150.png"),
        "塞尔比": ("yinggelan", WPBSA + "Mark-Selby-copy-150x150.png"),
        "韦克林": ("yinggelan", WPBSA + "Chris-Wakelin-170x170.png"),
    },
}
_URLS = frozenset(url for roster in PLAYERS.values() for _, url in roster.values())


def safe_photo(url):
    return url if isinstance(url, str) and url in _URLS else None


def for_matches(matches):
    """A name shared by incompatible entries must never borrow the other side's picture."""
    found = {}
    for match in matches:
        roster = PLAYERS.get(match.get("competition"), {})
        for side in ("home", "away"):
            badge = str(match.get(side + "_badge") or "")
            for player in sources.side_players(match.get(side)):
                if player not in roster:
                    continue
                flag, url = roster[player]
                if not badge.endswith((f"/nationalFlag/{flag}.png/0", f"/nationalFlag/{flag}.png")):
                    found[player] = None
                else:
                    found.setdefault(player, url)
    return {name: url for name, url in found.items() if url}
