from typing import Dict, Type, List
from .shared.base_agent import BaseAgent

class AgentRegistry:
    """Registry for managing and discovering agents"""
    _agents: Dict[str, Type[BaseAgent]] = {}
    
    @classmethod
    def register(cls, name: str, agent_class: Type[BaseAgent]):
        """Register an agent class with a name"""
        cls._agents[name] = agent_class
    
    @classmethod  
    def get_agent(cls, name: str) -> BaseAgent:
        """Get an agent instance by name"""
        if name not in cls._agents:
            raise ValueError(f"Unknown agent: {name}")
        return cls._agents[name]()
    
    @classmethod
    def get_agent_class(cls, name: str) -> Type[BaseAgent]:
        """Get an agent class by name"""
        if name not in cls._agents:
            raise ValueError(f"Unknown agent: {name}")
        return cls._agents[name]
    
    @classmethod
    def list_agents(cls) -> List[str]:
        """List all registered agent names"""
        return list(cls._agents.keys())

def register_agent(name: str):
    """Decorator to register an agent class"""
    def decorator(agent_class):
        AgentRegistry.register(name, agent_class)
        return agent_class
    return decorator