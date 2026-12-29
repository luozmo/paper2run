"""Source facts pinned before evaluating the application."""

from dataclasses import dataclass
from pathlib import Path

from app.config import ARTIFACTS_DIR

ROOT = ARTIFACTS_DIR / "evaluation"
STAGES = {
    "discovery": "仓库发现",
    "dataset": "数据集计划",
    "experiment": "实验执行",
    "metrics": "指标提取",
    "evaluation": "复现判定",
}


@dataclass(frozen=True)
class Sample:
    id: str
    title: str
    arxiv: str
    pdf_hash: str
    repository: str
    commit: str
    source_page: int | None
    experiment: str

    @property
    def paper_url(self) -> str:
        return f"https://arxiv.org/pdf/{self.arxiv}"

    @property
    def repo_url(self) -> str:
        return f"https://github.com/{self.repository}"

    def pdf(self, root: Path) -> Path:
        return root / "papers" / f"{self.id}.pdf"

    def archive(self, root: Path) -> Path:
        return root / "sources" / f"{self.id}-{self.commit}.zip"


@dataclass(frozen=True)
class Case(Sample):
    dataset: str
    metric: str
    target: float
    locator: str


CASES = (
    Case(
        "ndp",
        "Neural ODE Processes",
        "2103.12413v2",
        "c6fb14c8c4a46eb3d1ee54bc5f61b552c70312509fd4ecb921bb9e64cb1f3dbb",
        "crisbodnar/ndp",
        "42f6a5a33364d5c8fe01d984260ee67057ffb26e",
        2,
        "NDP · 一维正弦回归",
        "1D Sines · 按仓库生成合成数据",
        "MSE",
        0.0209,
        "第 7 页表 1 · NDP / Sine，表内 2.09 ± 0.12 乘以 10⁻²",
    ),
    Case(
        "attention",
        "Attention Is All You Need",
        "1706.03762v7",
        "bdfaa68d8984f0dc02beaca527b76f207d99b666d31d1da728ee0728182df697",
        "tensorflow/tensor2tensor",
        "bafdc1b67730430d38d6ab802cbd51f9d053ba2e",
        10,
        "Transformer big · 英译德",
        "WMT 2014 English–German · newstest2014",
        "BLEU",
        28.4,
        "第 8 页表 2 · Transformer (big) / EN-DE",
    ),
    Case(
        "bert",
        "BERT: Pre-training of Deep Bidirectional Transformers for Language Understanding",
        "1810.04805v2",
        "5692a5514787a8c6727b4ff3b726a3385798bc68e12138d1d4af83947e2acf6e",
        "google-research/bert",
        "eedf5716ce1268e56f0a50264a88cafad334ac61",
        2,
        "BERT Base · 单模型问答",
        "SQuAD 1.1 · 开发集",
        "F1",
        88.5,
        "第 7 页表 2 · BERT Base (Single) / Dev F1，按百分制",
    ),
    Case(
        "resnet",
        "Deep Residual Learning for Image Recognition",
        "1512.03385v1",
        "1e0651b6810ecba34a3dbc5b5b0209226f889004607c1f203540a48d64e5a93a",
        "KaimingHe/deep-residual-networks",
        "a7026cb6d478e131b765b898c312e25f9f6dc031",
        None,
        "ResNet-50 · 十裁剪分类",
        "ImageNet · 验证集",
        "Top-5 error",
        6.71,
        "第 6 页表 3 · ResNet-50 / Top-5 错误率，按百分制",
    ),
)

# The workbench can offer papers without prescribing a benchmark or metric.
SAMPLES = (
    Sample(
        "sgc",
        "Simplifying Graph Convolutional Networks",
        "1902.07153v2",
        "1151ecd729ecbc9fe51e09d0a5ece2ae2f326bb03cd64f6a2158ec43c083af2e",
        "Tiiiger/SGC",
        "2c7a2727e82e462d8ef9d6e57f0b08888e16488f",
        2,
        "SGC · 节点分类与文档分类",
    ),
    *CASES,
)
