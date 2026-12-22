"""How 整点新闻's columns are gathered into subjects, each block of stories sharing one photo.

A photo is only worth showing where it is tall enough to be read, so stories of neighbouring
subjects stand together and one of them lends the block its picture. Pure data: no drawing here.
"""

from __future__ import annotations

# The subjects, in the order they stand down a column, with the tags (news_brief's vocabulary) of each.
SUBJECTS = (
    ("politics", ("时政", "外交", "冲突", "两岸")),
    ("tech", ("科技", "航空")),
    ("economy", ("经济", "产业", "金融", "能源")),
    ("society", ("社会", "公卫", "灾害", "司法", "环境")),
    ("culture", ("体育", "文化")),
)
# A subject with a single story joins the first of these that is on the page.
NEIGHBOURS = {
    "politics": ("society", "economy", "tech", "culture"),
    "tech": ("economy", "society", "politics", "culture"),
    "economy": ("tech", "politics", "society", "culture"),
    "society": ("politics", "culture", "economy", "tech"),
    "culture": ("society", "tech", "economy", "politics"),
}
MIN_BLOCK = 2
# A longer block is split in two, so it shows two photos.
MAX_BLOCK = 5


def subject_of(tag):
    """The subject of a tag; an unknown one (要闻) is society's."""
    return next((name for name, tags in SUBJECTS if tag in tags), "society")


def story_blocks(stories):
    """``stories`` (in the brief's order) as a list of blocks, every story in exactly one, order kept inside."""
    groups = {}
    for story in stories:
        groups.setdefault(subject_of(story.get("tag")), []).append(story)
    order = {id(story): index for index, story in enumerate(stories)}
    for name, _tags in SUBJECTS:
        if len(groups.get(name, ())) and len(groups[name]) < MIN_BLOCK and len(groups) > 1:
            home = next(other for other in NEIGHBOURS[name] if other in groups)
            groups[home] = sorted(groups[home] + groups.pop(name), key=lambda story: order[id(story)])
    blocks = []
    for name, _tags in SUBJECTS:
        block = groups.get(name)
        if not block:
            continue
        if len(block) > MAX_BLOCK:
            half = (len(block) + 1) // 2
            blocks += [block[:half], block[half:]]
        else:
            blocks.append(block)
    return blocks


def photo_first(block, story):
    """``block`` opened by ``story``, the one whose photo it shows."""
    return [story] + [item for item in block if item is not story]
