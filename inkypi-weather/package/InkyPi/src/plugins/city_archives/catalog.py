"""Small bilingual index, keyed by Library of Congress Prints & Photographs IDs.

The item for any entry is https://www.loc.gov/pictures/item/<record>/ .
Keep these curated titles and notes with the individual digital print identifiers.
No scanned photographs are bundled with the plugin.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Print:
    record: str
    location: str
    period: str
    title: str
    caption: str
    byline: str
    resource: str
    note: str

    @property
    def small_url(self):
        return f"https://tile.loc.gov/storage-services/service/pnp/{self.resource}r.jpg"

    @property
    def url(self):
        # These six records have a reference scan but no 1024 px derivative.
        if self.record in {"2018734535", "2018704895", "2018704104", "2003663583", "2018705128", "90705512"}:
            return self.small_url
        return f"https://tile.loc.gov/storage-services/service/pnp/{self.resource}v.jpg"


@dataclass(frozen=True)
class Comparison:
    # Each pair is identified by print, viewing direction and distance along
    # the promenade. The old print contains two stereo exposures of one view.
    path: str
    stereo_box: tuple[float, float, float, float]
    modern_box: tuple[float, float, float, float]
    date: str = "2024.06.15"
    credit: str = "Famartin · CC BY-SA 4.0"

    @property
    def url(self):
        filename = self.path.rsplit("/", 1)[-1]
        return f"https://thumb.wikimedia.org/wikipedia/commons/thumb/{self.path}/960px-{filename}"


# The modern frames are crops of Famartin's photographs, under CC BY-SA 4.0.
# Source and license links are also included in the plugin settings.
COMPARISONS = {
    "89711596": Comparison(
        "b/b8/2024-06-15_09_53_40_View_from_the_middle_of_the_Brooklyn_Bridge_looking_northwest_"
        "along_the_pedestrian_walkway_in_Manhattan,_New_York_City,_New_York.jpg",
        (.076, .048, .502, .915), (.264, .099, .912, .997)),
    "2017645520": Comparison(
        "9/94/2024-06-15_09_55_03_View_from_the_pedestrian_walkway_of_the_Brooklyn_Bridge_"
        "northwestward_towards_the_Manhattan_tower_in_Manhattan,_New_York_City,_New_York.jpg",
        (.079, .046, .499, .881), (.199, .119, .841, 1.0)),
}


GENTHE = "Arnold Genthe"
HINE = "Lewis W. Hine"
HILLER = "Charles M. Hiller"
SF, NY, LA, HK = "旧金山", "纽约", "洛杉矶", "香港"
CITIES = {SF: "SAN FRANCISCO", NY: "NEW YORK CITY", LA: "LOS ANGELES", "上海": "SHANGHAI", HK: "HONG KONG"}
STEREO = "立体照片的两幅画面取景略有不同。透过专用的观片器，左眼与右眼各见其一，眼前的街景便有了纵深。"

PRINTS = (
    Print("90713569", SF, "约 1934", "还未合龙的金门桥", "Golden Gate Bridge under construction",
          HILLER, "cph/3c00000/3c00000/3c00600/3c00678",
          "近岸的桥墩上架着起重设备，海峡对面的桥塔已经立起。两岸之间仍是整片开阔的水面，桥面还没有伸向海峡。"),
    Print("2019634519", "上海", "1901", "南京路的市声", "The bazaars of Nankin Road",
          "Underwood & Underwood", "stereo/1s10000/1s19000/1s19600/1s19682",
          "从画面两侧的招牌读起，再沿行人的去向看街巷深处。出版商把南京路的两幅街景印在同一张立体相片上。"),
    Print("2018675665", LA, "1915.05", "车站边的报童", "A newsboy near the Southern Pacific Depot",
          HINE, "nclc/03400/03472",
          "南太平洋铁路车站附近，一个九岁的孩子在卖报。海因在照片说明里记下他的年龄，也记下路人对这个孩子的评价。"),
    Print("2015651519", SF, "1885–1900", "马车穿过市场街", "Market Street, San Francisco",
          "Isaiah West Taber", "ppmsca/39900/39911",
          "从临街楼上望去，轨道在市场街中央交会，马车和行人各自穿行。右侧山墙还留着醒目的广告，远处的车流已融入薄雾。"),
    Print("2017645520", NY, "1904", "桥上的步道", "On the promenade, Brooklyn Bridge",
          "Underwood & Underwood", "stereo/1s00000/1s05000/1s05700/1s05764", STEREO),
    Print("2017770824", SF, "1938.11", "报馆门前的读者", "Readers outside the Chinatown newspaper",
          "Dorothea Lange", "fsa/8b32000/8b32500/8b32562",
          "旧金山唐人街，几位戴帽的男子在报馆门口停下脚步。按兰格留下的照片说明，他们正在读广州失守的消息。"),
    Print("97507726", HK, "约 1907", "一艘帆船驶过", "A Chinese junk passing in Hong Kong harbor",
          "H. C. White Co.", "stereo/1s10000/1s19000/1s19100/1s19100",
          "一艘木帆船从香港的港湾驶过。摄影师将两个角度的海港印在同一张相纸上，通过立体观片器可以看出船身与岸线的距离。"),
    Print("99403559", SF, "1934.07.16", "造桥的日子", "Golden Gate Bridge E4",
          HILLER, "cph/3c20000/3c22000/3c22700/3c22793",
          "希勒为这张金门桥工程照留下了精确的日期和简短的编号 E4。把不同阶段的照片放在一起，便能看出大桥如何一步步跨过海峡。"),
    Print("2018677788", LA, "1915.05", "兄弟俩的报摊", "Two brothers selling papers",
          HINE, "nclc/03900/03962",
          "海因在洛杉矶记录下这对卖报的兄弟。哥哥九岁，弟弟七岁。照片说明里还保留了弟弟的绰号 Red。"),
    Print("2018704989", SF, "1906.04", "震后的唐人街", "On the ruins, Chinatown",
          GENTHE, "agc/7a55000/7a55000/7a55000",
          "1906 年 4 月，根特再次把镜头对准唐人街。这张照片在不同版本的摄影集中有过不同题名，都在告别震前的老街。"),
    Print("2018734535", NY, "1934.03.27", "博物馆里的曼哈顿", "Museum of the City of New York",
          "Samuel H. Gottscho", "gsc/5a02000/5a02100/5a02137",
          "哥茨乔在第五大道与第 103 街交会处的纽约市立博物馆拍下展陈。馆藏记录连取景的方向也标了出来，镜头从展品左侧望去。"),
    Print("2018704895", SF, "1896–1906", "盛装去拜访", "Dressed for a formal visit, Chinatown",
          GENTHE, "agc/7a08000/7a08800/7a08848",
          "根特把这张唐人街的照片题作《盛装去拜访》。从衣裳的纹饰到人物的姿态，这一次出门留下了细致的记录。"),
    Print("98507402", HK, "约 1896", "维港的船影", "In the harbor of Hong Kong",
          "Strohmeyer & Wyman", "stereo/1s10000/1s19000/1s19100/1s19151",
          "两幅港湾照片之间的细微差别，保存了早期立体摄影的观看方式。左眼和右眼分别看一幅，近处的船就会从港口的背景里浮现。"),
    Print("91729136", SF, "约 1934", "南岸桥塔", "The south shore of the Golden Gate Bridge project",
          "未署名", "cph/3c00000/3c02000/3c02700/3c02734",
          "从金门海峡的南岸看造桥工程，画面里最显眼的结构是大桥的支撑。档案保留了工程名称和大致年份，没有标出摄影师。"),
    Print("2018677786", LA, "1915.05", "只剩一份报纸", "A young newspaper seller",
          HINE, "nclc/03900/03960",
          "一个约十一岁的女孩，手中只拿着一份报纸。这幅照片来自海因记录美国童工的系列，原始题注也记下了她叫卖时的神情。"),
    Print("2018704104", SF, "1896–1906", "唐人街的孩子", "Children in Chinatown",
          GENTHE, "agc/7a10000/7a10000/7a10058",
          "根特在旧金山唐人街拍下街头的孩子。馆藏中的这件实物是一张用于放映的幻灯片，原始照片则拍于地震前的十年间。"),
    Print("89711596", NY, "约 1899", "漫步布鲁克林桥", "On the promenade, Brooklyn Bridge",
          "Strohmeyer & Wyman", "stereo/1s00000/1s06000/1s06600/1s06663", STEREO),
    Print("2009634265", SF, "约 1906", "街边升起炊烟", "Street cooking after the earthquake and fire",
          GENTHE, "cph/3c30000/3c38000/3c38700/3c38705",
          "大地震与火灾之后，居民把做饭的地方搬到了街头。根特的镜头这一次对准了露天的厨房，记录灾后日常生活的一角。"),
    Print("2018677785", LA, "1915.05", "六岁的卖报人", "A six-year-old newsboy",
          HINE, "nclc/03900/03959",
          "1915 年春天，海因走上洛杉矶街头，记录孩子们卖报的生活。这名报童只有六岁，原来的照片说明里还记着一次找零的小插曲。"),
    Print("2003663583", SF, "1904", "领事馆的一家人", "A family from the Consulate, Chinatown",
          GENTHE, "cph/3b10000/3b19000/3b19300/3b19300",
          "根特给这张唐人街人物照留下了简短的题名。上面记录了这个家庭和领事馆的联系，但没有逐一写出他们的姓名。"),
    Print("2007663896", SF, "约 1906", "从空中看旧金山", "San Francisco from above",
          "Geo. R. Lawrence Co.", "ppmsca/73500/73526",
          "摄影机升到约六百英尺的高度，把地震与火灾之后的旧金山收进一幅宽阔的全景。街道的走向和街区的轮廓在高处格外清楚。"),
    Print("2018705128", SF, "1896–1906", "街头舞剑人", "The sword dancer, Chinatown",
          GENTHE, "agc/7a09000/7a09100/7a09137",
          "根特以《舞剑人》为题，把这次街头表演收入了他的唐人街系列。人物动作与周边街景在同一张底片里定格。"),
    Print("2011631173", SF, "1980–2006", "海峡上的金门桥", "Golden Gate Bridge, San Francisco",
          "Carol M. Highsmith", "highsm/12900/12979",
          "与三十年代的工程记录相对照，海史密斯的彩色透明片呈现了建成后的金门桥。馆方给出了一段时间范围，没有确定到某一年。"),
    Print("90705512", SF, "约 1934", "金门桥的工地", "Golden Gate Bridge D2",
          HILLER, "cph/3b40000/3b44000/3b44700/3b44743",
          "这幅金门桥的影像在希勒的工程记录里编号 D2。不同机位的工程照片保留下建桥时的结构，也留下了当年的海岸线。"),
)
