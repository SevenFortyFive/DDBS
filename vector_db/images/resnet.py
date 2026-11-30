"""CPU inference for the ImageNet-pretrained ResNet-18 descriptor."""

from functools import lru_cache
from threading import Lock

from ..errors import Problem


_load_lock = Lock()


@lru_cache(maxsize=1)
def _encoder():
    try:
        import torch
        from torchvision.models import ResNet18_Weights, resnet18
    except (ImportError, OSError, RuntimeError) as error:
        raise Problem(503, 'PyTorch 或 TorchVision 无法载入。请在 database-hw 中安装 requirements-resnet.txt。') from error

    weights = ResNet18_Weights.IMAGENET1K_V1
    try:
        network = resnet18(weights=weights)
    except (OSError, RuntimeError, ValueError, EOFError) as error:
        raise Problem(503, '无法加载 ResNet-18 的 ImageNet 权重。首次运行须能访问 download.pytorch.org。') from error
    network.fc = torch.nn.Identity()
    network.to('cpu').eval()
    return torch, network, weights.transforms()


def load_resnet():
    """Load and cache the pretrained network once in each inference process."""
    with _load_lock:
        return _encoder()


def extract_resnet(image):
    """Return the 512 values after global average pooling, before classification."""
    torch, network, transform = load_resnet()
    with torch.inference_mode():
        return network(transform(image).unsqueeze(0))[0].cpu().numpy()
